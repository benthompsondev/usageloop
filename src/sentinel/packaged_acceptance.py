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

from PySide6.QtCore import QPoint, QSettings, Qt, QTimer
from PySide6.QtGui import QFontDatabase, QTextLayout
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton, QSystemTrayIcon, QWidget

from . import i18n
from .app_controller import ApplicationController
from .app_state import AppSettings, AppStateStore, ProviderViewState
from .desktop import MainWindow
from .diagnostics import ConnectionStatus
from .history import SafeHistory
from .product import PRODUCT
from .startup import StartupState
from .transport import TransportTimeoutError
from .monitoring import normalize_activity, MonitoringSnapshot, normalize_monitoring
from .updates import HostArtifact, UpdateCheckResult, parse_release


def require(condition: bool, detail: str) -> None:
    # PyInstaller optimizes away assert statements.
    if not condition:
        raise RuntimeError(detail)


def cut_words(root: QWidget) -> list[str]:
    """Visible text that doesn't fit the space its label or button was given."""
    cut = []
    for button in root.findChildren(QPushButton):
        if button.isVisible() and button.text() and button.width() < button.sizeHint().width():
            cut.append(button.text())
    for label in root.findChildren(QLabel):
        if not label.isVisible() or not label.text():
            continue
        if label.wordWrap():
            short = label.height() + 1 < label.heightForWidth(label.width())
        else:
            plain = label.textFormat() != Qt.TextFormat.RichText and label.objectName() != "statusPill"
            wanted = label.fontMetrics().horizontalAdvance(label.text()) if plain else label.sizeHint().width()
            short = label.width() + 1 < wanted or label.height() + 2 < label.fontMetrics().height()
        if short:
            cut.append(label.text())
    return cut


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


class NoStartup:
    def is_enabled(self):
        return False

    def state(self):
        return StartupState.OFF

    def set_enabled(self, _enabled):
        raise RuntimeError("Acceptance must not change startup registration")


class SyntheticUpdater:
    def __init__(self):
        self.checks = 0
        artifact = HostArtifact.for_host(PRODUCT.version)
        self.notes = ("Update notes keep wrapped sentences together.",
                      "The update panel shows the published changes.")
        self.release = parse_release({
            "tag_name": PRODUCT.version,
            "html_url": PRODUCT.releases_url,
            "body": ("A sample introduction.\n\n## Update summary\n"
                     "- **Update notes** keep wrapped\n  sentences together.\n"
                     "- The update panel shows the [published changes](https://example.invalid).\n"
                     "## Other details\n- Quit from the tray."),
            "assets": [
                {"name": name, "browser_download_url": f"{PRODUCT.releases_url}/{name}"}
                for name in (artifact.payload_name, artifact.checksum_name)
            ],
        }, installed_version="1.4.1")

    def check(self):
        self.checks += 1
        return UpdateCheckResult("update_available", self.release)

    def __getattr__(self, name):
        raise RuntimeError(f"Acceptance must not download or install: {name}")


def check_providers(window, store, target: Path, before: dict) -> None:
    """Both optional subscriptions, from switched off to a full three-card overview."""
    from .agy import Bucket
    from .agy_runtime import StartRecord
    from .agy_schedule import AgySchedule
    from .provider_view import percent_text
    app = QApplication.instance()

    def settle() -> None:
        for _ in range(5):
            app.processEvents()

    def capture(widget, name: str) -> None:
        settle()
        require(widget.grab().save(str(target / name)), f"{name} capture failed")

    controller = window.controller
    require(window.codex_panel.isVisibleTo(window.dashboard_page), "Codex alone must keep its own dashboard")
    window.show_page(1)
    settle()
    for key in ("agy", "claude"):
        parts = window.provider_settings[key]
        require(not parts["toggle"].isChecked() and parts["more"].isHidden(), "An optional subscription started on")
    # The packaged check must not touch a real account, so the readers stay idle.
    with patch.object(window.antigravity, "_begin"), patch.object(window.claude, "_begin"):
        for key, reader in (("agy", window.antigravity), ("claude", window.claude)):
            parts = window.provider_settings[key]
            parts["toggle"].click()
            settle()
            require(parts["more"].isVisible() and not parts["background"].isChecked(), "Turning one on changed defaults")
            reader.cancel()
    saved = store.load()
    require(saved.antigravity_enabled and saved.claude_enabled and not saved.automation_enabled
            and not saved.agy_schedule.enabled and not saved.claude_schedule.enabled,
            "Optional monitoring changed scheduling")
    window.refresh_clock()
    capture(window.providers_card, "provider-settings.png")
    window.resize(1366, 900)
    window.show_page(0)
    for reader in (window.antigravity, window.claude):
        reader.ready_again()
    settle()
    require(all(window.overview.cards[key].action.isVisible() for key in ("agy", "claude")), "No way to start a first check")
    capture(window, "providers-empty.png")
    observed = time.time()
    window.antigravity.present((Bucket("5h", 99.8733, observed + 9100), Bucket("weekly", 37, observed + 250000),
                                Bucket("5h", 100, None, "Claude / GPT"),
                                Bucket("weekly", 83, observed + 400000, "Claude / GPT")), observed)
    window.claude.present((Bucket("5h", 64, observed + 12000, "Claude"),
                           Bucket("weekly", 71, observed + 250000, "Claude")), observed)
    original = controller.settings
    if window.agy_controls.supported:
        from .schedule_controls import ScheduleDialog
        for controls in filter(lambda each: each.supported, (window.agy_controls, window.claude_controls)):
            editor = controls.dialog(controls.plan())
            require(isinstance(editor, ScheduleDialog) and not editor.plan().enabled, "A schedule defaulted on")
            editor.mode.setCurrentIndex(editor.mode.findData("weekly"))
            from PySide6.QtCore import QTime
            for n, field in enumerate(editor.times[1:]):
                field.setTime(QTime(7 if n < 5 else 9, 30 if n < 5 else 0))
            editor.show()
            settle()
            require(editor.plan().mode == "weekly" and all(t.isVisible() for t in editor.times[1:])
                    and not editor.times[0].isVisible(), "The schedule editor lost a day")
            require(editor.height() <= 520 and editor.width() <= 680, "The schedule editor exceeds a small screen")
            fields = editor.labels[1:] + editor.times[1:]
            require(all(editor.rect().contains(a.geometry()) and
                        not any(a.geometry().intersects(b.geometry()) for b in fields[:i])
                        for i, a in enumerate(fields)), "Schedule fields overlap or clip")
            capture(editor, f"{controls.provider}-schedule.png")
            editor.reject()
            editor.deleteLater()
        controller.settings = replace(original, agy_schedule=AgySchedule(True, "weekly"))
        window.agy_controls.reset, window.agy_controls.notice = int(observed + 9100), ""
        window.agy_controls.last = StartRecord(observed - 8900, "scheduled", "verified", int(observed + 9100))
        window.agy_controls.render()
    for width, columns in ((720, 2), (1366, 3)):
        window.resize(width, 900)
        window.refresh_clock()
        settle()
        cards = window.overview.grid.cards
        row = [card for card in cards if card.y() == cards[0].y()]
        require(window.width() == width and len(cards) == 3 and len(row) == columns, "Cards did not fit their window")
        require(len({card.height() for card in row}) == 1, "Cards in one row have different heights")
        require(window.pages.widget(0).horizontalScrollBar().maximum() == 0, "The overview scrolls sideways")
        require(window.overview.cards["agy"].primary.value.accessibleName()
                == percent_text(99.9, "{0:g}% remaining"), "A partly used allowance was rounded to full")
        require(window.overview.partner.isVisible() and all(row.isVisible() for row in window.overview.rows.values()),
                "A strip or schedule is missing")
        if window.agy_controls.supported:
            last = window.overview.rows["agy"].last
            require(last.isVisible() and last.text() == window.agy_controls.last_text(observed)
                    and last.height() >= last.heightForWidth(last.width()), "The last Gemini start is missing or cut off")
            # The longest explanations a held start can need.
            for status in ("needs_review", "other_account"):
                window.agy_controls.status, window.agy_controls.notice = status, window.agy_controls.message(status)
                window.agy_controls.render()
                settle()
                shown = window.overview.rows["agy"].text
                require(shown.text() == window.agy_controls.notice and shown.height() >= shown.heightForWidth(shown.width()),
                        "The explanation for an unclear start is cut off")
            window.agy_controls.status = window.agy_controls.notice = ""
            window.agy_controls.render()
            settle()
        capture(window, f"overview-{width}.png")
    for name in ("agy", "claude"):
        window.show_dashboard_view(name)
        settle()
        require(window.pages.widget(0).horizontalScrollBar().maximum() == 0, "Details scroll sideways")
        capture(window, f"details-{name}.png")
    # A badge, an earlier day and the longest names all ask for room at once.
    for age, name in ((5 * 3600, "older"), (50 * 3600, "days-old")):
        for reader in (window.antigravity, window.claude):
            reader.checked = observed - age
        for width in (720, 1024, 1196, 1366):
            for view in ("overview", "agy", "claude"):
                window.show_dashboard_view(view)
                window.resize(width, 900)
                window.refresh_clock()
                settle()
                page = window.dashboard_views[view]
                # Without system fonts every letter is a box, so widths mean nothing.
                cut = cut_words(page) if QFontDatabase.families() else []
                require(not cut, f"Cut off at {width} in {view}: {cut}")
                if view == "overview" and width in (1024, 1196):
                    capture(window, f"overview-{name}-{width}.png")
    window.show_dashboard_view("overview")
    controller.settings = original
    for controls in (window.agy_controls, window.claude_controls):
        controls.changed()
    window.show_mini_usage()
    settle()
    panels = window.mini_usage_window.provider_panels
    require(all(panel.isVisible() and panel.amount.text() for panel in panels.values()), "Missing mini quota")
    capture(window.mini_usage_window, "providers-mini.png")
    window.mini_usage_window.close()
    window.show_page(1)
    for key in ("agy", "claude"):
        window.provider_settings[key]["toggle"].click()
    settle()
    require(asdict(store.load()) == before, "Turning subscriptions off changed existing preferences")
    window.show_page(0)
    settle()
    require(window.codex_panel.isVisible(), "The Codex dashboard did not come back")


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
                    controller = ApplicationController([provider], store)
                    controller.start()
                    updater = SyntheticUpdater()
                    window = MainWindow(controller, {"codex": provider}, NoStartup(),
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
                        for page, name in enumerate(("dashboard", "settings", "about", "history")):
                            window.nav_buttons[page].click()
                            for _ in range(4):
                                app.processEvents()
                            require(window.pages.currentIndex() == page, "Navigation failed")
                            require(window.size().width() == width, "Window exceeded supported width")
                            if page == 1:
                                require(window.language_choice.currentData() == language, "Language selection mismatch")
                                def row_y(control):
                                    return control.mapTo(window, QPoint()).y()
                                require(max(row_y(window.automation_toggle), row_y(window.startup_toggle))
                                        < row_y(window.schedule_mode) < row_y(window.language_choice)
                                        < row_y(window.monitoring_options.interval), "Settings order changed")
                            if page == 2:
                                require(window.update_panel.isVisible(), "Updates missing from About")
                                require(window.update_panel.action_button.isVisible(), "Update action missing")
                            require(window.grab().save(str(target / f"{name}-{width}x{height}.png")), "Capture failed")
                    window.nav_buttons[1].click()
                    state_before_connection = store.path.read_bytes()
                    window.connection_button.click()
                    require(window.thread_pool.waitForDone(5_000), "Connection check did not finish")
                    app.processEvents()
                    require(window.connection_status.text() == i18n.tr("Sign-in needed"),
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
                    check_providers(window, store, target, before)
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
                    require(not window.allowance_history.saved, "Usage history was saved without opting in")
                    snapshot.tabs.setCurrentIndex(snapshot.HISTORY_TAB)
                    app.processEvents()
                    require(not snapshot.history_panel.isHidden(), "The usage check did not reach History")
                    require(snapshot.grab().save(str(target / "usage-history.png")), "History capture failed")
                    window.guide_button.click()
                    window.show_welcome()
                    require(window.thread_pool.waitForDone(5_000), "Welcome connection check did not finish")
                    app.processEvents()
                    for dialog, name in ((window.allowance_guide, "allowance-guide"), (window.welcome, "welcome")):
                        require(dialog.isVisible(), f"{name} did not open")
                        require(dialog.grab().save(str(target / f"{name}.png")), f"{name} capture failed")
                        dialog.close()
                    require(asdict(store.load()) == before, "Opening a guide changed settings")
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
                    window.show_mini_usage()
                    mini = window.mini_usage_window
                    require(mini is not None and mini.countdown.text() and mini.bar.value() == 82,
                            "Mini view did not use the shared allowance snapshot")
                    app.processEvents()
                    require(mini.grab().save(str(target / "mini-usage.png")), "Mini view capture failed")
                    mini.close()
                    window.nav_buttons[2].click()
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
                    window.show_page(1)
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
                    report["languages"].append({"language": language, "pages": 4,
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

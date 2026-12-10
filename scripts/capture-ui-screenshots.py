"""Render deterministic Codex-only screenshots with no provider traffic."""

from __future__ import annotations

import argparse
from dataclasses import replace
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
from unittest.mock import patch

from PySide6.QtCore import QSettings, QTime, Qt
from PySide6.QtWidgets import QApplication, QDateTimeEdit, QMessageBox, QScrollArea, QWidget

from sentinel.app_controller import ApplicationController
from sentinel.app_state import AppStateStore, ProviderViewState
from sentinel.desktop import MainWindow
from sentinel.diagnostics import ConnectionStatus
from sentinel.history import SafeHistory
from sentinel.i18n import configure_language, tr
from sentinel.product import PRODUCT
from sentinel.providers import CompatibilityResult
from sentinel.monitoring import normalize_activity, normalize_monitoring
from sentinel.updates import ReleaseAsset, ReleaseInfo, UpdateCheckResult


class PreviewProvider:
    provider_id = "codex"

    def __init__(self, state: ProviderViewState):
        self.state = state
        self.connection_status = ConnectionStatus.CONNECTED

    def detect(self) -> ProviderViewState:
        return self.state

    def check_connection(self, _runtime_identity) -> ConnectionStatus:
        return self.connection_status

    def read_usage_snapshot(self, _runtime_identity):
        state = self.state
        return normalize_monitoring({
            "rateLimits": {
                "limitId": "codex",
                "planType": "plus",
                "primary": {
                    "usedPercent": state.used_percent,
                    "windowDurationMins": 300,
                    "resetsAt": state.reset_at,
                },
                "secondary": {
                    "usedPercent": state.weekly_used_percent,
                    "windowDurationMins": 10080,
                    "resetsAt": state.weekly_reset_at,
                },
            },
            "rateLimitResetCredits": {"availableCount": 2, "credits": [
                {"id": "preview-a", "status": "available", "resetType": "codexRateLimits",
                 "grantedAt": int(state.usage_checked_at) - 6 * 86400,
                 "expiresAt": int(state.usage_checked_at) + 13 * 3600},
                {"id": "preview-b", "status": "available", "resetType": "codexRateLimits",
                 "expiresAt": int(state.usage_checked_at) + 8 * 86400},
            ]},
        }, state.usage_checked_at)

    def read_token_activity(self, _runtime_identity):
        observed = self.state.usage_checked_at
        today = datetime.fromtimestamp(observed, timezone.utc).date()
        tokens = (185_400, 742_915, 234_600, None, 441_000, 197_800, 81_500,
                  None, 465_000, 38_950, 0, 670_600, 491_000, 375_000)
        buckets = [
            {"startDate": (today - timedelta(days=offset)).isoformat(), "tokens": value}
            for offset, value in enumerate(tokens) if value is not None
        ]
        return normalize_activity({"summary": {"lifetimeTokens": 12_340_120},
                                   "dailyUsageBuckets": buckets}, observed)

    def probe(self) -> CompatibilityResult:
        return CompatibilityResult(True, "Waiting", "Compatibility confirmed.", self.state.runtime_identity)


class PreviewStartup:
    def is_enabled(self) -> bool:
        return False

    def set_enabled(self, _enabled: bool) -> None:
        return None


class PreviewUpdater:
    def check(self):
        raise AssertionError("Screenshot rendering must not contact GitHub.")


def save(
    window: MainWindow,
    target: Path,
    app: QApplication,
    *,
    focus: QWidget | None = None,
) -> None:
    window.hide()
    app.processEvents()
    window.show()
    for _ in range(3):
        app.processEvents()
    if focus is not None:
        window.activateWindow()
        focus.setFocus(Qt.FocusReason.OtherFocusReason)
        for _ in range(2):
            app.processEvents()
    if not window.grab().save(str(target), "PNG"):
        raise RuntimeError(f"Could not save {target}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--interactive", action="store_true", help="Keep the synthetic app open; no provider traffic.")
    parser.add_argument("--updates-only", action="store_true", help="Capture About updates at multiple sizes and the revised Settings page.")
    parser.add_argument("--guarded-clock", action="store_true", help="Preview a running clock alongside an unconfirmed earlier start.")
    parser.add_argument("--usage-snapshot", action="store_true", help="Capture the Dashboard and its read-only usage dialog.")
    parser.add_argument("--connection-check", action="store_true", help="Capture the settings connection check using synthetic results.")
    parser.add_argument("--language-review", action="store_true", help="Capture translated pages, update states and confirmation dialogs.")
    parser.add_argument(
        "--platform",
        choices=("Windows", "Linux"),
        default="Windows",
        help=(
            "Which host surface to render. Linux captures only the two pages "
            "that actually differ, so the shared pages stay one set of images."
        ),
    )
    parser.add_argument(
        "--allow-foreign-host",
        action="store_true",
        help="Render the Windows set from a non-Windows machine anyway.",
    )
    parser.add_argument("--compatibility-failure", action="store_true", help="Preview a failed read-only check and its recovery.")
    args = parser.parse_args()
    if args.platform == "Windows" and os.name != "nt" and not args.allow_foreign_host:
        # Font metrics differ per host, so rendering the Windows set from Linux
        # rewrites every published Windows screenshot with a subtly different
        # image. That has already happened once by accident.
        parser.error(
            "Refusing to rewrite the Windows screenshots from a non-Windows host. "
            "Use --platform Linux for the Linux set, or pass --allow-foreign-host "
            "if you really mean to re-render the Windows images here."
        )
    args.output.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    # Keep public screenshots stable between runs while expressing the fixture
    # in local time, just like the desktop UI does.
    now = datetime(2030, 1, 15, 7, 30).astimezone().timestamp()
    codex = ProviderViewState(
        "codex", "Codex", True, True, "Ready", "Fixed reset verified.",
        "codex-runtime", "0.96.0", int(now + 3 * 3600 + 42 * 60), now - 60,
        "Anchor verified", 18, now - 60, 34, int(now + 4 * 24 * 3600),
    )
    if args.usage_snapshot:
        codex = replace(codex, weekly_used_percent=92)
    if args.guarded_clock or args.language_review:
        codex = replace(codex, last_action="ANCHOR_NOT_VERIFIED", outcome_category="GUARDED",
                        quota_state="ANCHORED")
    with tempfile.TemporaryDirectory() as directory, \
            patch("sentinel.i18n.QSettings") as settings_factory:
        # Language controls in the preview must never save over the installed
        # app's preferences, even when the interactive harness is used.
        preferences = QSettings(str(Path(directory) / "language.ini"), QSettings.Format.IniFormat)
        preferences.setValue("language", os.environ.get("USAGELOOP_LANGUAGE", "system"))
        settings_factory.return_value = preferences
        settings_factory.Status = QSettings.Status
        configure_language()
        provider = PreviewProvider(codex)
        provider.history = SafeHistory(Path(directory) / "history.jsonl")
        for offset, outcome in ((-86400, "failed_guarded"), (-3 * 3600, "verified")):
            if args.guarded_clock or args.language_review:
                outcome = "failed_guarded"
            attempt = provider.history.reserve_trigger(
                mode="rollover", idempotency_key=f"preview:{abs(offset)}", boundary_reset_at=None,
                model="gpt-5.6-luna", reasoning_effort="low", now=now + offset,
            )
            provider.history.transition_trigger(attempt.attempt_id, "launch_attempted", now=now + offset + 1)
            provider.history.transition_trigger(attempt.attempt_id, outcome, now=now + offset + 30)
        controller = ApplicationController(
            [provider], AppStateStore(Path(directory) / "state.json")
        )
        controller.start()
        controller.set_automation_enabled(True)
        window = MainWindow(
            controller, {"codex": provider}, PreviewStartup(), updater=PreviewUpdater(),
            confirm_enable=lambda: False, confirm_bootstrap=lambda: False,
            confirm_install=lambda _version: False,
            # Pinning the host keeps a capture run comparable no matter which
            # machine renders it. Most pages are identical on both.
            platform_name=args.platform,
        )
        window.clock_timer.stop()
        window.automation_timer.stop()
        # Show the weekly routine and pause control in the public dashboard.
        window.schedule_mode.setCurrentIndex(window.schedule_mode.findData("weekly"))
        controller.set_weekly_start_times(
            ((4, 0), (4, 0), (4, 0), (4, 0), (4, 0), (5, 0), (5, 0))
        )
        window._sync_weekly_editor()
        controller.apply_compatibility("codex", CompatibilityResult(
            not args.compatibility_failure,
            "Needs attention" if args.compatibility_failure else "Ready",
            "The Codex compatibility check failed safely. No automatic request was sent."
            if args.compatibility_failure else "Compatibility confirmed.",
            codex.runtime_identity,
        ))
        window.refresh_clock(now=now)
        if args.interactive:
            window.resize(1040, 750)
            window.show()
            return app.exec()
        if args.connection_check:
            window.resize(1040, 720)
            window.show_page(1)
            window.show()
            app.processEvents()
            card = window.settings_connection_card
            window.pages.widget(1).ensureWidgetVisible(card, 12, 12)
            for status in (ConnectionStatus.CONNECTED, ConnectionStatus.SIGN_IN_REQUIRED):
                provider.connection_status = status
                window.connection_button.click()
                if not window.thread_pool.waitForDone(5_000):
                    raise RuntimeError("The synthetic connection check did not finish.")
                app.processEvents()
                if window.connection_result != (codex.runtime_identity, status):
                    raise RuntimeError("The synthetic connection result was not shown.")
                target = args.output / f"connection-{status.value}.png"
                if not card.grab().save(str(target), "PNG"):
                    raise RuntimeError(f"Could not save {target}")
            window.close()
            return 0
        if args.language_review:
            for width, height in ((720, 560), (1366, 768)):
                window.resize(width, height)
                window.refresh_clock(now=now)
                window.show_page(0)
                save(window, args.output / f"dashboard-{width}x{height}.png", app)
                window.show_page(1)
                save(window, args.output / f"settings-{width}x{height}.png", app)
                window.show_page(window.SCHEDULE_PAGE)
                for mode in ("daily", "weekly"):
                    window.schedule_mode.setCurrentIndex(window.schedule_mode.findData(mode))
                    window.weekly_custom_days.toggle.setChecked(mode == "weekly")
                    window.refresh_clock(now=now)
                    for _ in range(4): app.processEvents()
                    settings_page = window.pages.widget(1)
                    settings_page.ensureWidgetVisible(window.daily_time_row if mode == "daily" else window.weekly_group_cards[0], 10, 20)
                    save(window, args.output / f"{mode}-{width}x{height}.png", app)
                window.show_page(2)
                for state in ("idle", "available", "error", "downloaded"):
                    window.update_panel.reset()
                    if state == "available":
                        window.update_panel._operation_completed("check", UpdateCheckResult("update_available", ReleaseInfo(
                            "1.4.1", (tr("Updates are easier to find in About."),), PRODUCT.releases_url,
                            ReleaseAsset("preview", "https://example.invalid/unused"),
                            ReleaseAsset("preview.sha256", "https://example.invalid/unused"))))
                    elif state == "error":
                        window.update_panel._operation_failed("check", tr("GitHub replied with an error ({0}). Try again later.").format(503))
                    elif state == "downloaded":
                        window.update_panel._set_state("downloaded", tr("Installer downloaded and its SHA-256 checksum matched the release.")
                            if window.is_windows else tr("Update downloaded, its SHA-256 checksum matched the release, and it unpacked cleanly. Installing will close UsageLoop and reopen it."))
                        window.update_panel.action_button.setText(tr("Install update" if window.is_windows else "Install and restart"))
                    window.show_page(2)
                    save(window, args.output / f"about-{state}-{width}x{height}.png", app)
            dialog = QMessageBox(QMessageBox.Icon.Question, tr("Install {0} update?").format(PRODUCT.display_name),
                tr("The verified installer for version {0} is ready. {1} will close and the normal per-user setup window will open.").format("1.4.1", PRODUCT.display_name)
                if window.is_windows else tr("Version {0} is available.").format("1.4.1") + "\n\n" + tr("Update downloaded, its SHA-256 checksum matched the release, and it unpacked cleanly. Installing will close UsageLoop and reopen it."),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, window)
            save(dialog, args.output / "install-confirmation.png", app)
            dialog.close()
            window.show_recent_starts()
            save(window.recent_starts_dialog, args.output / "recent-starts.png", app)
            window.recent_starts_dialog.close()
            window.close()
            return 0
        if args.usage_snapshot:
            window.resize(1366, 900)
            window.refresh_usage_button.click()
            if not window.thread_pool.waitForDone(5_000):
                raise RuntimeError("The synthetic usage snapshot did not finish.")
            app.processEvents()
            window.refresh_clock(now=now)
            save(window, args.output / "dashboard.png", app)
            window.usage_cards.reset_details_button.click()
            dialog = window.usage_snapshot
            if dialog is None or dialog.snapshot is None:
                raise RuntimeError("The synthetic usage snapshot was not shown.")
            dialog.present(now=now)
            save(dialog, args.output / "banked-resets.png", app)
            dialog.tabs.setCurrentIndex(dialog.ALLOWANCE_TAB)
            save(dialog, args.output / "usage-snapshot.png", app)
            dialog.tabs.setCurrentIndex(dialog.ACTIVITY_TAB)
            dialog.activity_button.click()
            if not window.thread_pool.waitForDone(5_000):
                raise RuntimeError("The synthetic token activity read did not finish.")
            app.processEvents()
            if dialog.activity_grid.count() != 21:
                raise RuntimeError("The synthetic token activity was not shown.")
            save(dialog, args.output / "token-activity.png", app)
            dialog.close()
            window.show_mini_usage()
            window.refresh_clock(now=now)
            save(window.mini_usage_window, args.output / "mini-usage.png", app)
            window.mini_usage_window.close()
            window.show_page(1)
            save(window, args.output / "settings.png", app)
            window.close()
            return 0
        if args.guarded_clock:
            window.resize(1366, 900)
            save(window, args.output / "dashboard-guarded-clock.png", app)
            window.show_recent_starts()
            save(window.recent_starts_dialog, args.output / "recent-starts-guarded.png", app)
            window.recent_starts_dialog.close()
            (args.output / "technical-summary.txt").write_text(window.diagnostic_text.text(), encoding="utf-8")
            window.close()
            return 0
        if args.updates_only:
            window.show_page(2)
            for state in ("idle", "available"):
                window.update_panel.reset()
                if state == "available":
                    window.update_panel._operation_completed("check", UpdateCheckResult(
                        "update_available", ReleaseInfo(
                            "1.4.1", (tr("Updates are easier to find in About."),),
                            PRODUCT.releases_url,
                            ReleaseAsset("preview", "https://example.invalid/unused"),
                            ReleaseAsset("preview.sha256", "https://example.invalid/unused"),
                        ),
                    ))
                for width, height in ((720, 560), (1024, 768), (1280, 720),
                                      (1366, 768), (1600, 900), (1920, 1080)):
                    window.resize(width, height)
                    window.show_page(2)
                    save(window, args.output / f"about-{state}-{width}x{height}.png", app)
            window.resize(1366, 768)
            window.show_page(1)
            save(window, args.output / "settings-1366x768.png", app)
            window.close()
            return 0
        if args.platform == "Linux":
            # Settings names the Linux session; About uses the Linux updater.
            window.resize(1366, 768)
            window.show_page(1)
            save(window, args.output / "settings-linux.png", app)
            window.show_page(2)
            save(window, args.output / "updates-linux.png", app)
            save(window, args.output / "about-linux.png", app)
            window.close()
            return 0

        window.show_recent_starts()
        save(window.recent_starts_dialog, args.output / "recent-starts.png", app)
        window.recent_starts_dialog.close()
        for width, height in (
            (1024, 768),
            (1280, 720),
            (1366, 768),
            (1600, 900),
            (1920, 1080),
        ):
            window.resize(width, height)
            save(window, args.output / f"dashboard-{width}x{height}.png", app)
        # Use the 1600x900 composition for the README hero so the current
        # window, schedule, and weekly guard are visible in one frame.
        window.resize(1600, 900)
        save(window, args.output / "dashboard.png", app)

        evening_now = datetime(2030, 1, 15, 20, 0).timestamp()
        evening_reset = int(datetime(2030, 1, 15, 23, 30).timestamp())
        controller.update_provider_state(replace(codex, reset_at=evening_reset))
        window.refresh_clock(now=evening_now)
        save(window, args.output / "dashboard-weekly-evening.png", app)
        controller.update_provider_state(codex)
        window.refresh_clock(now=now)

        window.resize(1040, 720)
        window.show_page(1)
        save(window, args.output / "settings.png", app)
        window.show_page(window.SCHEDULE_PAGE)
        window.schedule_mode.setCurrentIndex(window.schedule_mode.findData("daily"))
        window.daily_time.setTime(QTime(4, 0))
        window.refresh_clock(now=now)
        save(window, args.output / "settings-daily.png", app)
        window.schedule_mode.setCurrentIndex(window.schedule_mode.findData("weekly"))
        controller.set_weekly_start_times(
            ((4, 0), (4, 0), (4, 0), (4, 0), (4, 0), (5, 0), (5, 0))
        )
        window._sync_weekly_editor()
        window.refresh_clock(now=now)
        window.resize(1366, 768)
        save(window, args.output / "settings-weekly.png", app)
        window.weekday_quick_time.setCurrentSection(
            QDateTimeEdit.Section.MinuteSection
        )
        save(
            window,
            args.output / "settings-weekly-time-focused.png",
            app,
            focus=window.weekday_quick_time,
        )
        window.weekly_custom_days.toggle.setChecked(True)
        window.resize(1366, 900)
        app.processEvents()
        settings = window.pages.widget(1)
        if isinstance(settings, QScrollArea):
            settings.ensureWidgetVisible(window.weekly_preview_card, 24, 24)
        save(window, args.output / "settings-weekly-expanded.png", app)
        window.resize(1024, 768)
        app.processEvents()
        if isinstance(settings, QScrollArea):
            settings.ensureWidgetVisible(window.weekly_preview_card, 24, 24)
        save(window, args.output / "settings-weekly-expanded-1024x768.png", app)
        window.weekly_custom_days.toggle.setChecked(False)
        release = ReleaseInfo(
            "1.4.1",
            (
                "UsageLoop now keeps working safely if its local state files become unreadable.",
                "Daily start times are checked before they are saved.",
            ),
            "https://example.invalid/preview",
            ReleaseAsset(PRODUCT.installer_filename, "https://github.com/example/installer"),
            ReleaseAsset(PRODUCT.checksum_filename, "https://github.com/example/checksum"),
        )
        window.update_panel._operation_completed(
            "check", UpdateCheckResult("update_available", release)
        )
        window.show_page(2)
        save(window, args.output / "updates.png", app)

        window.show_page(2)
        save(window, args.output / "about.png", app)
        window.show_page(0)
        controller.set_automation_enabled(False)
        window.refresh_clock(now=now)
        save(window, args.output / "dashboard-automation-off.png", app)
        controller.update_provider_state(
            replace(codex, installed=False, status="Needs attention", reset_at=None)
        )
        window.refresh_clock(now=now)
        save(window, args.output / "dashboard-provider-missing.png", app)
        controller.update_provider_state(
            replace(codex, status="Needs attention", detail="Capability probe failed safely.")
        )
        window.refresh_clock(now=now)
        save(window, args.output / "dashboard-compatibility-failure.png", app)
        controller.update_provider_state(replace(codex, last_verified_at=now - 7 * 3600))
        window.refresh_clock(now=now)
        save(window, args.output / "dashboard-stale.png", app)
        controller.update_provider_state(
            ProviderViewState.waiting(
                "codex",
                "Codex",
                installed=True,
                runtime_identity=codex.runtime_identity,
            )
        )
        controller._save_settings(replace(
            controller.settings, first_run_complete=False,
            checked_runtime_identities={}, compatible_runtime_identities={},
            schedule_mode="continuous",
            weekly_start_times=None,
        ))
        provider.history = SafeHistory(Path(directory) / "first-run-history.jsonl")
        window.refresh_clock(now=now)
        window.resize(1040, 720)
        save(window, args.output / "dashboard-first-run.png", app)
        window.resize(1920, 1080)
        save(window, args.output / "dashboard-first-run-1920x1080.png", app)
        controller.set_automation_enabled(True)
        controller.apply_compatibility("codex", CompatibilityResult(
            True, "Ready", "Compatibility confirmed.", codex.runtime_identity,
        ))
        controller.update_provider_state(replace(
            codex, quota_state="UNANCHORED", last_verified_at=None,
            usage_checked_at=now, reset_at=int(now + 5 * 3600),
        ))
        window.resize(1366, 768)
        window.refresh_clock(now=now)
        save(window, args.output / "dashboard-unanchored.png", app)
        window.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

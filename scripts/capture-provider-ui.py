"""Render the provider dashboard in every state that matters, with invented readings.

Nothing here reaches a provider: the readers are handed numbers directly and
their checks are replaced, so this can run on any machine at any time.

    python scripts/capture-provider-ui.py output-folder
    python scripts/capture-provider-ui.py output-folder --only three partner --sizes 1672x941 720x900
"""

from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import datetime, timedelta
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

spec = importlib.util.spec_from_file_location("capture_ui", ROOT / "scripts" / "capture-ui-screenshots.py")
capture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(capture)

from sentinel.install_ownership import Installation
from sentinel.agy import Bucket  # noqa: E402
from sentinel.agy_runtime import StartRecord  # noqa: E402
from sentinel.agy_schedule import AgySchedule  # noqa: E402
from sentinel.app_controller import ApplicationController  # noqa: E402
from sentinel.app_state import AppStateStore, ProviderViewState  # noqa: E402
from sentinel.desktop import DesktopShell, MainWindow  # noqa: E402
from sentinel.history import SafeHistory  # noqa: E402
from sentinel.i18n import configure_language, tr  # noqa: E402
from sentinel.monitoring import normalize_monitoring  # noqa: E402
from sentinel.providers import CompatibilityResult  # noqa: E402
from sentinel.usage_reader import Problem  # noqa: E402

HOUR, DAY = 3600, 86400


def codex_reading(now: float, *, weekly_only: bool = False, age: int = 60, resets: int = 2):
    windows = {"primary": {"usedPercent": 28, "windowDurationMins": 300, "resetsAt": int(now + 102 * 60)},
               "secondary": {"usedPercent": 17, "windowDurationMins": 10_080, "resetsAt": int(now + 4 * DAY + 6 * HOUR + 600)}}
    if weekly_only:
        windows = {"primary": windows["secondary"]}
    return normalize_monitoring({"accountId": "sample", "rateLimits": {
        "limitId": "codex", "planType": "plus", **windows},
        "rateLimitResetCredits": {"availableCount": resets, "credits": [
            {"id": f"sample-{index}", "status": "available", "resetType": "codexRateLimits",
             "expiresAt": int(now + (9 + index * 8) * DAY)} for index in range(resets)]}}, now - age)


def agy_buckets(now: float, *, gemini: float = 99.8733, partner: float = 100.0) -> tuple[Bucket, ...]:
    return (Bucket("5h", gemini, now + 4 * HOUR + 11 * 60, "Gemini"), Bucket("weekly", 91.42, now + 5 * DAY + 2 * HOUR, "Gemini"),
            Bucket("5h", partner, None if partner == 100 else now + 3 * HOUR, "Claude / GPT"),
            Bucket("weekly", 97.0, now + 6 * DAY + 4 * HOUR, "Claude / GPT"))


def claude_buckets(now: float, *, used: float = 36.0) -> tuple[Bucket, ...]:
    return (Bucket("5h", 100 - used, now + 2 * HOUR + 48 * 60, "Claude"),
            Bucket("weekly", 71.0, now + 2 * DAY + 14 * HOUR, "Claude"),
            Bucket("weekly", 88.0, now + 2 * DAY + 14 * HOUR, "Opus"))


class Preview:
    """The real window over a temporary state folder."""

    def __init__(self, directory: Path, now: float, *, agy: bool, claude: bool, automation: bool = True,
                 schedules: bool = True, weekly_only: bool = False, platform: str = "Windows",
                 seen: bool = False):
        self.now = now
        state = ProviderViewState(
            "codex", "Codex", True, True, "Ready", "Fixed reset verified.", "codex-runtime", "0.96.0",
            None if weekly_only else int(now + 102 * 60), now - 60, "Anchor verified", 28, now - 60, 17,
            int(now + 4 * DAY + 6 * HOUR + 600))
        if seen:
            # The latest start found a running window it could not attribute.
            state = replace(state, last_action="ANCHOR_NOT_VERIFIED", outcome_category="GUARDED",
                            quota_state="ANCHORED")
        provider = capture.PreviewProvider(state)
        provider.history = SafeHistory(directory / "history.jsonl")
        today = int(datetime.fromtimestamp(now).replace(hour=4, minute=0, second=0).timestamp() - now)
        for offset, outcome in ((today - 2 * DAY, "verified"), (today - DAY, "verified"), (today, "verified")):
            attempt = provider.history.reserve_trigger(
                mode="rollover", idempotency_key=f"preview:{abs(offset)}", boundary_reset_at=None,
                model="gpt-5.6-luna", reasoning_effort="low", now=now + offset)
            provider.history.transition_trigger(attempt.attempt_id, "launch_attempted", now=now + offset + 1)
            if seen and offset == today:
                provider.history.transition_trigger(attempt.attempt_id, "request_possibly_sent", now=now + offset + 2)
                provider.history.transition_trigger(
                    attempt.attempt_id, "failed_guarded", outcome="anchor_not_verified",
                    observed_state="ANCHORED", window_reset_at=int(now + 102 * 60), now=now + offset + 30)
                continue
            provider.history.transition_trigger(attempt.attempt_id, outcome, now=now + offset + 30)
        self.controller = ApplicationController([provider], AppStateStore(directory / "state.json"))
        self.controller.start()
        self.controller.set_automation_enabled(automation)
        if automation:
            self.controller.set_schedule_mode("daily")
            self.controller.set_daily_start_time(4, 0)
        if agy:
            self.controller.set_antigravity(True)
            if schedules:
                self.controller.set_agy_schedule(AgySchedule(True, "daily", account_tag="a" * 64))
        if claude:
            self.controller.set_claude(True)
            if schedules:
                self.controller.set_claude_schedule(AgySchedule(True, "continuous", account_tag="b" * 64))
        self.window = window = MainWindow(
            self.controller, {"codex": provider}, capture.PreviewStartup(), updater=capture.PreviewUpdater(),
            confirm_enable=lambda: False, confirm_bootstrap=lambda: False, confirm_install=lambda _version: False,
            platform_name=platform)
        for timer in (window.clock_timer, window.automation_timer):
            timer.stop()
        self.controller.apply_compatibility("codex", CompatibilityResult(
            True, "Ready", "Compatibility confirmed.", state.runtime_identity))
        for reader in (window.antigravity, window.claude):
            reader.check = lambda **_options: None
        window.monitor_identity = state.runtime_identity
        window.monitor_snapshot = codex_reading(now, weekly_only=weekly_only)
        if agy:
            window.antigravity.present(agy_buckets(now), now - 60)
            window.agy_controls.reset = now + 4 * HOUR + 11 * 60
            window.agy_controls.status = "active"
            if schedules:
                begun = datetime.fromtimestamp(now).replace(hour=4, minute=0, second=0).timestamp()
                window.agy_controls.last = StartRecord(begun, "scheduled", "verified", int(begun + 5 * HOUR))
        if claude:
            window.claude.present(claude_buckets(now), now - 60)
            window.claude.reading = SimpleNamespace(plan="pro", extra_usage=False)
            window.claude_controls.reset = now + 2 * HOUR + 48 * 60
            window.claude_controls.status = "active"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--only", nargs="*", default=[])
    parser.add_argument("--sizes", nargs="*", default=["1672x941"])
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    now = (datetime.now().replace(hour=18, minute=42, second=0, microsecond=0)).timestamp()

    def three(agy=True, claude=True, **options):
        return lambda folder: Preview(folder, now, agy=agy, claude=claude, **options)

    def change(step, **options):
        def build(folder):
            preview = three(**options)(folder)
            step(preview, preview.window)
            return preview
        return build

    def stale(preview, window):
        window.monitor_snapshot = codex_reading(now, age=5 * HOUR)
        window.antigravity.checked = window.claude.checked = now - 5 * HOUR
        window.claude.problem = Problem(tr("Couldn’t read your limits"), tr("Claude Code didn’t return your plan limits. Check your connection and try again."))

    def empty(preview, window):
        window.monitor_snapshot = None
        window.antigravity.buckets = window.claude.buckets = ()

    def broken(preview, window):
        window.antigravity.buckets = window.claude.buckets = ()
        window.antigravity.problem = Problem(
            tr("Install the Antigravity CLI"),
            tr("UsageLoop reads your limits through Google’s command-line tool. Install it and sign in, then check again."),
            tr("Get the Antigravity CLI"), "install")
        from sentinel.claude_usage import problem_for
        window.claude.problem = problem_for("sign_in_required", None)

    def checking(preview, window):
        window.antigravity.busy = window.claude.busy = True
        window.claude.buckets = ()

    def paused(preview, window):
        preview.controller.pause_until_tomorrow(now=now)
        for controls, save in ((window.agy_controls, preview.controller.set_agy_schedule),
                               (window.claude_controls, preview.controller.set_claude_schedule)):
            tomorrow = (datetime.fromtimestamp(now) + timedelta(days=1)).replace(hour=4, minute=0).timestamp()
            save(replace(controls.plan(), paused_until=tomorrow))

    def low(preview, window):
        window.antigravity.present(agy_buckets(now, gemini=11.6, partner=64.0), now - 60)
        window.claude.present(claude_buckets(now, used=93.0), now - 60)

    def starts(preview, window):
        """One start, one window the provider renewed and one it was used for directly."""
        agy, claude = window.agy_controls.history, window.claude_controls.history
        for history, hours, origin, model in ((agy, 6, "scheduled", "gemini"), (claude, 2.2, "rollover", "haiku"),
                                              (claude, 7.4, "manual", "haiku")):
            history.origin = origin
            attempt = history.reserve_trigger(
                mode="rollover" if origin == "rollover" else "bootstrap", idempotency_key=f"preview:{model}:{round(hours * 10)}",
                boundary_reset_at=None, model=model, reasoning_effort="low", now=now - hours * HOUR)
            history.transition_trigger(attempt.attempt_id, "launch_attempted", now=now - hours * HOUR + 1)
            history.transition_trigger(attempt.attempt_id, "verified", now=now - hours * HOUR + 30)
        agy.record_clock("agy_provider_continued", int(now + 4 * HOUR), now - 50 * 60)
        window.show_start_history()

    def check(preview, window):
        window.show_schedule_check()

    def trouble(preview, window):
        window.startup_manager.is_enabled = lambda: False
        window.agy_controls.status = "sign_in_required"
        window.agy_controls.notice = window.agy_controls.message("sign_in_required")
        window.show_schedule_check()

    def welcome(preview, window):
        # A first run: nothing chosen yet.
        window.controller.settings = replace(window.controller.settings, automation_enabled=False, schedule_set_at=None)
        window.show_welcome()

    def view(name):
        return lambda preview, window: window.show_dashboard_view(name)

    def page(index):
        return lambda preview, window: window.show_page(index)

    def update_found(installation, platform="Windows"):
        """About, after a check found 9.9.9, for a copy the app doesn't own."""
        def step(preview, window):
            from sentinel.updates import ReleaseAsset, ReleaseInfo, UpdateCheckResult
            panel = window.update_panel
            panel.installation, panel.platform_name = installation, platform
            panel.is_windows = platform == "Windows"
            asset = ReleaseAsset("UsageLoop-Setup.exe", "https://github.com/example")
            panel._operation_completed("check", UpdateCheckResult("update_available", ReleaseInfo(
                "9.9.9", (), "https://github.com/benthompsondev/usageloop/releases/tag/v9.9.9", asset, asset)))
            window.show_page(2)
        return step

    scenes = {
        "one": lambda folder: Preview(folder, now, agy=False, claude=False),
        "two": lambda folder: Preview(folder, now, agy=True, claude=False),
        "three": three(),
        "partner": change(view("agy")), "claude": change(view("claude")), "codex": change(view("codex")),
        "stale": change(stale), "empty": change(empty, schedules=False, automation=False), "setup": change(broken),
        "checking": change(checking), "paused": change(paused), "low": change(low),
        "weekly": change(lambda p, w: None, weekly_only=True), "schedules-off": change(lambda p, w: None, schedules=False, automation=False),
        "status": change(check), "status-trouble": change(trouble), "welcome": change(welcome, agy=False),
        "history": change(starts), "settings": change(page(1)), "about": change(page(2)),
        "codex-seen": change(view("codex"), seen=True),
        "codex-seen-history": change(lambda p, w: w.show_start_history(), seen=True),
        "about-aur": change(update_found(Installation("package", "aur"), "Linux")),
        "about-scoop": change(update_found(Installation("package", "scoop"))),
        "about-unowned": change(update_found(Installation("portable"))),
    }
    # The pictures must not depend on how this PC is set to sleep.
    with patch("sentinel.schedule_check.sleep_minutes", side_effect=lambda: sleeps), patch(
            "sentinel.i18n.QSettings") as factory, tempfile.TemporaryDirectory() as root:
        preferences = QSettings(str(Path(root) / "language.ini"), QSettings.Format.IniFormat)
        preferences.setValue("language", os.environ.get("USAGELOOP_LANGUAGE", "en"))
        factory.return_value = preferences
        factory.Status = QSettings.Status
        configure_language()
        for index, (name, build) in enumerate(scenes.items()):
            if args.only and name not in args.only:
                continue
            sleeps = 30 if name.startswith("status") else 0
            folder = Path(root) / str(index)
            folder.mkdir()
            with patch("sentinel.desktop.time.time", lambda: now), patch("sentinel.schedule_controls.time.time", lambda: now):
                preview = build(folder)
                window = preview.window
                for size in args.sizes:
                    width, height = (int(part) for part in size.split("x"))
                    window.resize(width, height)
                    window.show()
                    for controls in (window.agy_controls, window.claude_controls):
                        controls.render()
                    window.refresh_clock(now=now)
                    for _ in range(4):
                        app.processEvents()
                    if window.focusWidget():
                        window.focusWidget().clearFocus()
                    window.refresh_clock(now=now)
                    for _ in range(4):
                        app.processEvents()
                    content = window.pages.currentWidget()
                    dialog = next((found for found in (window.schedule_check, window.welcome) if found is not None), None)
                    grab = (dialog or window).grab()
                    grab.save(str(args.output / f"{name}-{size}.png"))
                    bars = content.verticalScrollBar().maximum(), content.horizontalScrollBar().maximum()
                    print(name, size, "window", window.width(), window.height(), "scroll", *bars)
                if name == "three":
                    window.show_mini_usage()
                    window.refresh_clock(now=now)
                    for _ in range(4):
                        app.processEvents()
                    window.mini_usage_window.grab().save(str(args.output / "mini.png"))
                    window.mini_usage_window.close()
                    shell = DesktopShell(window)
                    shell.refresh_menu(now=now)
                    menu = shell.tray.contextMenu()
                    menu.ensurePolished()
                    menu.adjustSize()
                    menu.grab().save(str(args.output / "tray.png"))
                    shell.tray.hide()
                window.force_close = True
                window.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

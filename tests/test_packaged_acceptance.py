"""The packaged acceptance entry point must never construct a real provider."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from leftovers import close_leftover_windows
from sentinel.app import main


def setUpModule() -> None:
    close_leftover_windows()


class PackagedAcceptanceTests(unittest.TestCase):
    def test_real_pages_in_six_languages_without_production_startup(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch("sentinel.agy_controls.AgyHeadlessRunner", side_effect=AssertionError("Real Gemini")), \
                patch("sentinel.claude_usage.ClaudeCli", side_effect=AssertionError("Real Claude")), \
                patch("sentinel.claude_controls.ClaudeCli", side_effect=AssertionError("Real Claude")), \
                patch("sentinel.app.CodexProvider", side_effect=AssertionError("Real provider")), \
                patch("sentinel.app.AppStateStore", side_effect=AssertionError("Real settings")), \
                patch("sentinel.app.SingleInstanceGuard", side_effect=AssertionError("Real IPC")), \
                patch("sentinel.app.create_startup_manager", side_effect=AssertionError("Real startup")):
            self.assertEqual(0, main(["--ui-acceptance", directory]))
            report = json.loads((Path(directory) / "acceptance.json").read_text())
            self.assertTrue(report["passed"])
            self.assertEqual({"en", "zh_CN", "es", "pt_BR", "fr", "ja"},
                             {entry["language"] for entry in report["languages"]})
            self.assertTrue(all(entry["usage_snapshot"] for entry in report["languages"]))
            self.assertTrue(all(entry["activity_refresh"] for entry in report["languages"]))
            self.assertTrue(all(entry["connection_check"] for entry in report["languages"]))
            for entry in report["languages"]:
                screenshots = {path.name for path in (Path(directory) / entry["language"]).glob("*.png")}
                self.assertEqual({
                    "provider-settings.png", "providers-empty.png", "history-720x560.png", "history-1366x768.png",
                    "about-1366x768.png", "about-720x560.png", "banked-resets.png", "confirmation.png",
                    "connection.png", "dashboard-1366x768.png", "dashboard-720x560.png", "dashboard-usage.png",
                    "mini-usage.png", "settings-1366x768.png", "settings-720x560.png", "token-activity.png",
                    *(["agy-schedule.png"] if os.name == "nt" else []),
                    "providers-mini.png", "overview-720.png", "overview-1366.png", "details-agy.png", "details-claude.png",
                    "overview-older-1024.png", "overview-older-1196.png",
                    "overview-days-old-1024.png", "overview-days-old-1196.png",
                    "update-available.png", "usage-snapshot.png", "weekly-schedule.png",
                    "usage-history.png", "allowance-guide.png", "welcome.png",
                }, screenshots, entry["language"])

"""The schedule status page, the scheduling step of the welcome, and the alerts that go with them."""
from __future__ import annotations

import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt, QTime
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from sentinel import i18n, schedule_check
from sentinel.app_state import AppStateStore
from sentinel.desktop import MainWindow
from sentinel.monitoring import MonitoringSettings
from sentinel.packaged_acceptance import cut_words
from sentinel.schedule import CONTINUOUS, DAILY, WEEKLY
from sentinel.schedule_check import Item, PcSettings, ScheduleCheckDialog, StartupNote, headline, pc_items, sleep_minutes
from sentinel.startup import StartupState
from sentinel.ui_theme import desktop_stylesheet
from sentinel.welcome import WelcomeDialog
from leftovers import close_leftover_windows
import test_codex_weeks as weeks


ON, OFF, BLOCKED, UNKNOWN = StartupState


def setUpModule() -> None:
    close_leftover_windows()


class PcTests(unittest.TestCase):
    def test_the_worst_news_comes_first(self):
        now = 1_000_000.0
        ready = Item("success", "Ready", starts_at=now + 3600)
        waiting, stuck = Item("info", "Waiting"), Item("warning", "Stuck")
        good, closed, blocked, unsure = (pc_items(state, 0, "Windows") for state in (ON, OFF, BLOCKED, UNKNOWN))
        for schedules, pc, sleep, expected in (
                ((ready,), good, 0, ("success", "Ready for the next start")),
                ((ready, waiting), good, 0, ("info", "Waiting")),
                ((ready, waiting), closed, 0, ("warning", "UsageLoop won’t open after a restart")),
                ((waiting, stuck), closed, 0, ("warning", "Stuck")),
                ((ready, waiting), blocked, 0, ("warning", "UsageLoop won’t open after a restart")),
                ((ready,), unsure, 0, ("info", "UsageLoop may not open after a restart")),
                ((ready, waiting), unsure, 0, ("info", "Waiting")),
                # Asleep before the start is worth a word. A start in ten minutes is not at risk.
                ((ready,), pc_items(ON, 30, "Windows"), 30, ("info", "This PC may be asleep then")),
                ((ready,), pc_items(ON, 90, "Windows"), 90, ("success", "Ready for the next start")),
                ((ready,), pc_items(ON, None, "Linux"), None, ("success", "Ready for the next start"))):
            with self.subTest(expected=expected, sleep=sleep):
                self.assertEqual(expected, headline(schedules, pc, sleep, now))

    def test_a_pc_that_cannot_say_when_it_sleeps_gets_no_claim_about_it(self):
        self.assertEqual(1, len(pc_items(ON, None, "Linux")))
        self.assertEqual(["success", "success"], [item.tone for item in pc_items(ON, 0, "Windows")])
        self.assertEqual(["startup", "power"], [item.fix for item in pc_items(OFF, 15, "Windows")])

    def test_the_welcome_is_never_cut_off_in_any_language(self):
        app = QApplication.instance() or QApplication([])
        app.setStyleSheet(desktop_stylesheet())
        self.addCleanup(app.setStyleSheet, "")
        for language in ("en", "es", "fr", "ja", "pt_BR", "zh_CN"):
            with self.subTest(language=language), patch.object(i18n, "_language", language):
                welcome = WelcomeDialog(MonitoringSettings())
                welcome.offer_schedule(True)
                welcome.show()
                # Without fonts, a test screen can be too narrow for the words. It then gets all of it.
                whole_screen = welcome.screen().availableGeometry().width()
                for width in (welcome.width(), welcome.minimumWidth()):
                    welcome.resize(width, 600)
                    app.processEvents()
                    if welcome.width() < whole_screen:
                        self.assertEqual(0, welcome.page.horizontalScrollBar().maximum(), width)
                welcome.close()

    @unittest.skipUnless(sys.platform == "win32", "Windows power settings")
    def test_the_sleep_setting_is_read_from_windows(self):
        found = sleep_minutes()
        self.assertTrue(found is None or 0 <= found < 100_000, found)

    def test_pc_settings_are_read_rarely_and_again_after_a_fix(self):
        reads = []
        pc = PcSettings(SimpleNamespace(state=lambda: reads.append(1) or ON))
        with patch.object(schedule_check, "sleep_minutes", return_value=5):
            self.assertEqual([(ON, 5)] * 3, [pc.read() for _ in range(3)])
            self.assertEqual(1, len(reads))
            pc.forget()
            pc.read()
        self.assertEqual(2, len(reads))


class CheckCase(weeks.SimulatedApp):
    """The real window against the pretend Codex, with the drawing left on."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(schedule_check, "sleep_minutes", lambda: self.sleep))
        self.sleep = 0
        self.alerts = []

    def show(self, *, mode: str | None = None, startup: StartupState = ON) -> MainWindow:
        self.open_app()
        window = self.window
        window.startup_manager = self.startup = Startup(startup)
        window.pc_settings = PcSettings(self.startup)
        window.notification_requested.connect(lambda title, text: self.alerts.append(title))
        if mode:
            self.schedule(mode)
        self.draw()
        return window

    def draw(self) -> None:
        MainWindow.refresh_clock(self.window, now=self.codex.now)

    def line(self) -> str:
        return self.window.schedule_card.check_line.text().removesuffix("  ›")

    def words(self) -> str:
        self.app.processEvents()
        return "\n".join(label.text() for label in self.window.schedule_check.findChildren(QLabel)
                         if label.isVisibleTo(self.window.schedule_check))

    def opened(self) -> ScheduleCheckDialog:
        self.window.schedule_card.check_line.click()
        self.draw()
        return self.window.schedule_check

    def fixes(self) -> list[str]:
        self.app.sendPostedEvents(None, 0)
        self.app.processEvents()
        return [button.text() for button in self.window.schedule_check.findChildren(QPushButton)
                if button.isVisibleTo(self.window.schedule_check)]


class CheckTests(CheckCase):
    def test_no_schedule_means_no_line(self):
        window = self.show()
        self.assertTrue(window.schedule_card.check_line.isHidden())
        self.schedule(WEEKLY)
        self.draw()
        self.assertFalse(window.schedule_card.check_line.isHidden())
        self.assertEqual("Ready for the next start", self.line())

    def test_it_says_when_it_starts_resets_and_starts_again(self):
        self.show(mode=WEEKLY)
        self.opened()
        shown = self.words()
        for expected in ("Next start", "Tomorrow at 6:00 AM", "Should reset", "Tomorrow at 11:00 AM", "Then starts again",
                         "Tomorrow at 11:01 AM"):
            self.assertIn(expected, shown)
        self.assertEqual(["Close"], self.fixes())

    def test_once_each_day_goes_on_the_next_day(self):
        self.show(mode=DAILY)
        self.opened()
        shown = self.words()
        self.assertIn("Tomorrow at 6:00 AM", shown)
        self.assertNotIn("Tomorrow at 11:01 AM", shown)

    def test_follow_my_usage_asks_for_a_first_window(self):
        window = self.show(mode=CONTINUOUS)
        self.until(weeks.at(5, 21, 5))
        self.draw()
        self.assertEqual("Waiting for your first window", self.line())
        self.opened()
        self.assertIn("Start my first window now", self.fixes())
        self.assertEqual([], self.codex.requests)

    def test_a_closed_app_after_a_restart_is_one_click_to_fix(self):
        self.show(mode=WEEKLY, startup=OFF)
        self.assertEqual("UsageLoop won’t open after a restart", self.line())
        self.opened()
        self.press("Turn on")
        self.assertEqual([True], self.startup.changes)
        self.assertEqual("Ready for the next start", self.line())
        self.assertNotIn("Turn on", self.fixes())

    def press(self, fix: str) -> None:
        self.fixes()
        next(b for b in self.window.schedule_check.findChildren(QPushButton) if b.text() == fix).click()
        self.draw()

    def test_an_entry_removed_while_the_app_runs_can_be_turned_on_again(self):
        window = self.show(mode=WEEKLY)
        self.assertTrue(window.startup_toggle.isChecked())
        self.startup.found = OFF
        window.pc_settings.forget()
        self.draw()
        self.assertFalse(window.startup_toggle.isChecked())
        self.opened()
        self.press("Turn on")
        self.assertEqual([True], self.startup.changes)
        self.assertTrue(window.startup_toggle.isChecked())

    def test_turned_off_in_windows_is_said_everywhere_and_left_alone(self):
        window = self.show(mode=WEEKLY, startup=BLOCKED)
        self.assertTrue(window.controller.set_start_with_windows(True))
        self.assertEqual("UsageLoop won’t open after a restart", self.line())
        self.opened()
        self.assertIn("turned off in Windows’ startup settings", self.words())
        self.assertEqual(["Startup settings", "Close"], self.fixes())
        self.assertFalse(window.startup_note.isHidden())
        self.assertIn("turned off in Windows’ startup settings", window.startup_note.words.text())
        with patch.object(schedule_check.QDesktopServices, "openUrl") as opened:
            self.press("Startup settings")
            window.startup_note.button.click()
        self.assertEqual(["ms-settings:startupapps"] * 2, [call.args[0].toString() for call in opened.call_args_list])
        # The switch still shows what was chosen here, and nothing was changed on anyone's behalf.
        self.assertTrue(window.startup_toggle.isChecked())
        self.assertTrue(window.controller.settings.start_with_windows)
        self.assertEqual([], self.startup.changes)
        # Back from Windows Settings, where it was turned on.
        self.startup.found = ON
        window._app_state_changed(Qt.ApplicationState.ApplicationActive)
        self.assertTrue(window.startup_note.isHidden())
        self.draw()
        self.assertEqual("Ready for the next start", self.line())

    def test_when_windows_cannot_be_read_it_says_so_without_a_warning(self):
        window = self.show(mode=WEEKLY, startup=UNKNOWN)
        self.assertEqual("UsageLoop may not open after a restart", self.line())
        self.assertIn("can’t tell", window.startup_note.words.text())
        self.opened()
        self.assertEqual(["Startup settings", "Close"], self.fixes())

    def test_turning_it_on_here_while_windows_has_it_off_says_so_at_once(self):
        window = self.show(startup=OFF)
        self.assertTrue(window.startup_note.isHidden())
        self.startup.when_on = BLOCKED
        window.startup_toggle.setChecked(True)
        self.draw()
        self.assertFalse(window.startup_note.isHidden())
        self.assertTrue(window.startup_toggle.isChecked())

    def test_the_setup_window_says_it_too_and_keeps_the_time_being_chosen(self):
        window = self.show(startup=BLOCKED)
        window.show_welcome()
        self.addCleanup(window.welcome.close)
        self.assertTrue(window.welcome.startup.isChecked())
        self.assertFalse(window.welcome.startup_note.isHidden())
        window.welcome.start_time.setTime(QTime(9, 45))
        self.startup.found = ON
        window.pc_settings.forget()
        self.draw()
        self.assertEqual(QTime(9, 45), window.welcome.start_time.time())
        self.assertTrue(window.welcome.startup_note.isHidden())

    def test_a_refused_change_puts_both_switches_back(self):
        window = self.show(startup=OFF)
        window.show_welcome()
        self.addCleanup(window.welcome.close)
        with patch.object(self.startup, "set_enabled", side_effect=PermissionError), \
                patch("sentinel.desktop.QMessageBox.warning") as warned:
            window.welcome.startup.setChecked(True)
        warned.assert_called_once()
        self.assertFalse(window.startup_toggle.isChecked())
        self.assertFalse(window.welcome.startup.isChecked())
        self.assertFalse(window.controller.settings.start_with_windows)

    def test_the_startup_note_fits_in_every_language(self):
        self.app.setStyleSheet(desktop_stylesheet())
        self.addCleanup(self.app.setStyleSheet, "")
        for language in ("en", "es", "fr", "ja", "pt_BR", "zh_CN"):
            for state in (BLOCKED, UNKNOWN):
                with self.subTest(language=language, state=state), patch.object(i18n, "_language", language):
                    note = StartupNote()
                    note.present(state)
                    note.resize(300, note.heightForWidth(300))
                    note.show()
                    self.app.processEvents()
                    self.assertEqual([], cut_words(note))
                    note.close()

    def test_a_pc_that_may_be_asleep_is_said_but_never_changed(self):
        self.sleep = 30
        window = self.show(mode=WEEKLY)
        self.assertEqual("This PC may be asleep then", self.line())
        dialog = self.opened()
        with patch("sentinel.desktop.open_power_settings") as opened:
            next(b for b in dialog.findChildren(QPushButton) if b.text() == "Power settings").click()
        opened.assert_called_once_with()

    def test_a_lost_sign_in_is_named_with_its_fix(self):
        self.show(mode=WEEKLY)
        self.codex.signed_out = True
        self.until(weeks.at(6, 6, 30))
        self.draw()
        self.assertEqual("Sign-in needed", self.line())
        self.opened()
        self.assertIn("Recheck Codex compatibility", self.fixes())
        self.assertIn("Sign in to the ChatGPT desktop app or Codex on this PC", self.words())
        self.assertEqual(["Scheduled start blocked"], self.alerts)
        self.codex.signed_out = False
        self.until(weeks.at(6, 9))
        self.draw()
        self.assertEqual("Ready for the next start", self.line())
        self.assertEqual(1, len(self.codex.requests))

    def test_nothing_in_the_check_sends_by_itself(self):
        self.show(mode=WEEKLY)
        self.opened()
        for _ in range(5):
            self.draw()
        self.assertEqual([], self.codex.requests)

    def test_the_line_opens_from_the_keyboard_and_keeps_its_place(self):
        window = self.show(mode=WEEKLY, startup=OFF)
        line = window.schedule_card.check_line
        self.assertEqual(Qt.FocusPolicy.StrongFocus, line.focusPolicy())
        self.assertEqual("Schedule status · UsageLoop won’t open after a restart", line.accessibleName())
        QTest.keyClick(line, Qt.Key.Key_Space)
        self.draw()
        dialog = window.schedule_check
        self.assertTrue(dialog.isVisible())
        before = dialog.findChildren(QPushButton)
        self.draw()
        self.assertEqual(before, dialog.findChildren(QPushButton), "a tick must not replace what has the focus")

    def test_the_first_automatic_start_is_announced_once(self):
        self.show(mode=WEEKLY)
        self.until(weeks.at(7, 12))
        self.assertGreater(len(self.codex.requests), 2)
        self.assertEqual(["Your schedule works"], self.alerts)


class Startup:
    """Startup as it's registered, and what Windows makes of it."""

    def __init__(self, found: StartupState):
        self.found = found
        self.when_on = ON
        self.changes = []

    def is_enabled(self) -> bool:
        return self.found is not OFF

    def state(self) -> StartupState:
        return self.found

    def set_enabled(self, enabled: bool) -> None:
        self.changes.append(enabled)
        self.found = self.when_on if enabled else OFF


class WelcomeScheduleTests(CheckCase):
    def welcome(self, **kwargs):
        window = self.show(**kwargs)
        window.show_welcome()
        return window, window.welcome

    def test_it_is_off_until_chosen_and_then_really_starts(self):
        window, welcome = self.welcome()
        self.assertFalse(welcome.schedule.isChecked())
        welcome.start_time.setTime(QTime(6, 30))
        self.assertFalse(self.controller.settings.automation_enabled)
        self.assertEqual([], self.codex.requests)
        welcome.schedule.click()
        saved = AppStateStore(self.folder / "app-state.json").load()
        self.assertEqual((True, WEEKLY, ((6, 30),) * 7),
                         (saved.automation_enabled, saved.schedule_mode, saved.weekly_start_times))
        self.assertEqual(WEEKLY, window.schedule_mode.currentData())
        self.until(weeks.at(6, 7))
        self.assertEqual(1, len(self.codex.requests))
        self.assertAlmostEqual(weeks.at(6, 6, 30), self.codex.requests[0], delta=120)

    def test_saying_no_to_the_explanation_leaves_it_off(self):
        window, welcome = self.welcome()
        window.confirm_enable = lambda: False
        welcome.schedule.click()
        self.assertFalse(welcome.schedule.isChecked())
        self.assertFalse(self.controller.settings.automation_enabled)

    def test_a_new_time_moves_the_schedule(self):
        _window, welcome = self.welcome()
        welcome.schedule.click()
        welcome.start_time.setTime(QTime(8, 15))
        self.assertEqual(((8, 15),) * 7, self.controller.settings.weekly_start_times)
        welcome.schedule.click()
        self.assertFalse(self.controller.settings.automation_enabled)
        self.assertEqual(((8, 15),) * 7, self.controller.settings.weekly_start_times)

    def test_a_routine_someone_already_has_is_left_alone(self):
        for mode, times, offered in ((DAILY, None, False), (CONTINUOUS, None, False),
                                     (WEEKLY, ((6, 0),) * 5 + ((9, 0),) * 2, False), (WEEKLY, ((6, 0),) * 7, True)):
            with self.subTest(mode=mode, times=times):
                window, welcome = self.welcome(mode=mode)
                if times:
                    self.controller.set_weekly_start_times(times)
                before = self.controller.settings
                window.show_welcome()
                self.assertEqual(offered, welcome.schedule_step.isVisibleTo(welcome))
                self.assertEqual("4" if offered else "3", welcome.extras_step.badge.text())
                self.assertEqual(before, self.controller.settings)
                welcome.close()
                self.close_app()


if __name__ == "__main__":
    unittest.main()

"""The shared provider dashboard: readers, cards, schedules, tray and mini view."""

from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QProcess, QRect
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from sentinel import i18n
from sentinel.agy import Bucket
from sentinel.agy_runtime import StartRecord
from sentinel.agy_schedule import AgySchedule
from sentinel.app_controller import ApplicationController
from sentinel.app_state import AppSettings, AppStateStore, ProviderViewState
from sentinel.desktop import DesktopShell, MainWindow
from sentinel.monitoring import normalize_monitoring
from sentinel.overview import codex_schedule, codex_view
from sentinel.presentation import operational_presentation
from sentinel.provider_view import (
    CardGrid, ProviderView, ScheduleRow, UsageCard, WindowView, countdown_text, friendly_number, summary_line, window_state,
)
from sentinel.ui_theme import desktop_stylesheet
from sentinel.usage_reader import REFRESH_SECONDS, Problem, ReadingCache, UsageReader
import test_desktop as desktop_fixtures

NOW = 1_800_000_000.0
LANGUAGE_CODES = ("en", "zh_CN", "es", "pt_BR", "fr", "ja")


def settle(times=5):
    for _ in range(times):
        QApplication.processEvents()


def snapshot(now=NOW, *, weekly_only=False):
    weekly = {"usedPercent": 17, "windowDurationMins": 10_080, "resetsAt": int(now + 300_000)}
    windows = {"primary": weekly} if weekly_only else {
        "primary": {"usedPercent": 28, "windowDurationMins": 300, "resetsAt": int(now + 6_120)}, "secondary": weekly}
    return normalize_monitoring({"accountId": "sample", "rateLimits": {
        "limitId": "codex", "planType": "plus", **windows}}, now)


class WordingTests(unittest.TestCase):
    def test_percentages_are_friendly_and_never_overstate(self):
        for value, shown in ((100, "100"), (99.97, "99.9"), (99.8733, "99.9"), (72, "72"), (91.42, "91.4"),
                             (0.02, "0.1"), (0, "0"), (43.0, "43")):
            with self.subTest(value=value):
                self.assertEqual(shown, friendly_number(value))

    def test_each_window_says_what_is_known(self):
        self.assertEqual("running", window_state(WindowView("five_hour", 60, NOW + 60), NOW))
        self.assertEqual("passed", window_state(WindowView("five_hour", 60, NOW - 60), NOW))
        self.assertEqual("idle", window_state(WindowView("five_hour", 100, None), NOW))
        self.assertEqual("unknown", window_state(WindowView("five_hour", 60, None), NOW))
        self.assertEqual("missing", window_state(None, NOW))
        self.assertEqual("No window running", countdown_text(WindowView("five_hour", 100, None), NOW))
        self.assertEqual("Resets in 1h 42m", countdown_text(WindowView("five_hour", 72, NOW + 6_120), NOW))
        line = summary_line("Gemini", ProviderView((WindowView("five_hour", 99.87, NOW + 60),
                                                    WindowView("weekly", 50, NOW - 1)), stale=True), NOW)
        self.assertEqual("Gemini · 5-hour 99.9% left · Older reading", line)


class ReadingCacheTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "last.json"

    def test_readings_survive_a_restart_without_account_details(self):
        cache = ReadingCache(self.path)
        buckets = (Bucket("5h", 64.0, NOW + 900, "Claude"), Bucket("weekly", 100.0, None, "Claude"))
        cache.save("claude", buckets, NOW)
        cache.save("agy", (Bucket("5h", 12.0, None, "Gemini"),), NOW)
        self.assertEqual((buckets, NOW), ReadingCache(self.path).load("claude", NOW + 60))
        self.assertEqual({"claude", "agy"}, set(json.loads(self.path.read_text(encoding="utf-8"))))
        cache.save("claude", (), 0)
        self.assertEqual(((), 0.0), cache.load("claude", NOW))
        self.assertTrue(cache.load("agy", NOW)[0])

    def test_damaged_future_or_ancient_files_are_ignored(self):
        for text in ("", "[]", '{"agy": 3}', '{"agy": {"checked_at": "x", "buckets": []}}',
                     '{"agy": {"checked_at": %s, "buckets": [["5h", 900, null, "Gemini"]]}}' % NOW):
            self.path.write_text(text, encoding="utf-8")
            self.assertEqual((), ReadingCache(self.path).load("agy", NOW)[0])
        ReadingCache(self.path).save("agy", (Bucket("5h", 50, None),), NOW)
        self.assertEqual((), ReadingCache(self.path).load("agy", NOW - 5)[0])
        self.assertEqual((), ReadingCache(self.path).load("agy", NOW + 30 * 86_400)[0])


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])

    def reader(self, *args, **options):
        class Reader(UsageReader):
            key = "sample"
            began = stopped = 0

            def _begin(self):
                self.began += 1

            def _stop(self):
                self.stopped += 1
        return Reader(*args, **options)

    def test_only_opted_in_background_checks_run_by_themselves(self):
        for enabled, background in ((False, True), (True, False), (True, True)):
            reader = self.reader(enabled, background)
            reader.tick(NOW)
            reader.tick(NOW + 1)
            self.assertEqual(int(enabled and background), reader.began)
            reader.set_enabled(False)
            self.assertFalse(reader.background)

    def test_one_check_at_a_time_and_missed_ones_are_not_replayed(self):
        reader = self.reader(True, True)
        reader.tick(NOW)
        reader.check()
        self.assertEqual(1, reader.began)
        reader.present((Bucket("5h", 50, None),), NOW)
        with patch("sentinel.usage_reader.time.monotonic", return_value=reader.next_read + 8 * REFRESH_SECONDS):
            reader.tick(NOW)
            reader.present((Bucket("5h", 50, None),), NOW)
            reader.tick(NOW)
        self.assertEqual(2, reader.began)

    def test_a_failed_check_keeps_the_last_numbers_and_says_so(self):
        reader = self.reader(True)
        reader.present((Bucket("5h", 50, NOW + 900),), NOW)
        reader.check()
        reader.fail(Problem("Title", "Details."))
        view = reader._view((WindowView("five_hour", 50, NOW + 900),), NOW + 60, ready=("", ""), checking="")
        self.assertIn("Details.", view.note)
        self.assertFalse(view.stale)
        self.assertTrue(reader.is_stale(NOW + 3_600))
        reader.fail(Problem("Title"), forget=True)
        self.assertEqual((), reader.buckets)

    def test_turning_off_discards_a_late_answer(self):
        reader = self.reader(True)
        reader.check()
        reader.set_enabled(False)
        self.assertEqual(1, reader.stopped)
        reader.present((Bucket("5h", 50, None),), NOW)
        self.assertEqual((), reader.buckets)


class CodexViewTests(unittest.TestCase):
    def view(self, current, **options):
        return codex_view(current, now=NOW, **({"interval": 0, "installed": True, "reading": False, "failed": False} | options))

    def test_weekly_leads_when_there_is_no_five_hour_limit(self):
        self.assertEqual(["five_hour", "weekly"], [w.name for w in self.view(snapshot()).windows])
        self.assertEqual(["weekly"], [w.name for w in self.view(snapshot(weekly_only=True)).windows])

    def test_states_without_a_reading_offer_one_next_step(self):
        self.assertEqual("Check now", self.view(None).action)
        self.assertEqual("Check connection", self.view(None, installed=False).action)
        self.assertEqual("", self.view(None, reading=True).action)
        self.assertEqual("Check connection", self.view(None, failed=True).action)
        self.assertTrue(self.view(snapshot(), failed=True).note)

    def test_schedule_row_follows_the_codex_engine(self):
        state = ProviderViewState("codex", "Codex", True, True, "Ready", "", "runtime", "1", int(NOW + 6_120), NOW,
                                  "Anchor verified", 28, NOW, 17, int(NOW + 300_000))
        settings = AppSettings(automation_enabled=True, schedule_mode="daily", daily_start_hour=4,
                               compatible_runtime_identities={"codex": "runtime"})

        def row(current, **options):
            return codex_schedule(current, state, operational_presentation(current, state, now=NOW), now=NOW,
                                  busy=False, **options)
        self.assertEqual(("on", "Pause"), (row(settings).state, row(settings).action_label))
        self.assertIn("Next start", row(settings).detail)
        self.assertEqual("Turn off", row(replace(settings, schedule_mode="continuous")).action_label)
        paused = row(replace(settings, automation_paused_until=NOW + 900))
        self.assertEqual(("paused", "Resume"), (paused.state, paused.action_label))
        self.assertEqual(("off", ""), (row(replace(settings, automation_enabled=False)).state,
                                       row(replace(settings, automation_enabled=False)).action_label))
        self.assertIn("nothing to start", row(settings, weekly_only=True).detail)


class CardTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])

    def test_cards_align_at_every_width_and_keep_equal_heights(self):
        view = ProviderView((WindowView("five_hour", 72, NOW + 6_120), WindowView("weekly", 83, NOW + 300_000)), checked_at=NOW)
        cards = [UsageCard(key, key, "Plan", "layers") for key in ("codex", "agy", "claude")]
        grid = CardGrid()
        self.addCleanup(grid.close)
        grid.set_cards(cards)
        for width, columns in ((1600, 3), (940, 3), (700, 2), (500, 1)):
            with self.subTest(width=width):
                grid.resize(width, 900)
                grid.show()
                for card in cards:
                    card.present(view, now=NOW)
                settle()
                first = [card for card in cards if card.y() == cards[0].y()]
                self.assertEqual(columns, len(first))
                self.assertEqual(1, len({card.height() for card in first}))
                self.assertLessEqual(max(card.geometry().right() for card in cards), width)

    def test_old_and_empty_readings_stay_readable(self):
        card = UsageCard("agy", "Antigravity", "Gemini", "layers")
        self.addCleanup(card.close)
        card.resize(420, 440)
        card.show()
        card.present(ProviderView((WindowView("five_hour", 99.8733, NOW + 900),), checked_at=NOW - 9_000, stale=True), now=NOW)
        self.assertEqual("Older reading", card.pill.text())
        self.assertEqual("99.9% remaining", card.primary.value.accessibleName())
        self.assertIn("99.8733", card.primary.value.toolTip())
        self.assertTrue(card.primary.bar.property("stale"))
        self.assertTrue(card.empty.isHidden())
        card.present(ProviderView(empty_title="Ready to check", action="Check now"), now=NOW)
        self.assertTrue(card.readings.isHidden())
        asked = MagicMock()
        card.action_requested.connect(asked)
        card.action.click()
        asked.assert_called_once()

    def row_of_cards(self, names=("ChatGPT & Codex", "Antigravity", "Claude")):
        cards = [UsageCard(key, name, "Shared allowance · Plus plan", "layers")
                 for key, name in zip(("codex", "agy", "claude"), names)]
        grid = CardGrid()
        grid.setStyleSheet(desktop_stylesheet())
        self.addCleanup(grid.close)
        grid.set_cards(cards)
        return grid, cards

    def show(self, grid, width, views):
        grid.resize(width, 900)
        grid.show()
        settle()
        for card, view in zip(grid.cards, views):
            card.present(view, now=NOW)
        grid.match()
        settle()

    def test_a_status_never_covers_the_name_beside_it(self):
        windows = (WindowView("five_hour", 72, NOW + 6_120), WindowView("weekly", 83, NOW + 300_000))
        fresh = ProviderView(windows, checked_at=NOW)
        old = replace(fresh, stale=True, checked_at=NOW - 9_000)
        grid, cards = self.row_of_cards()
        codex = cards[0]
        self.show(grid, 3000, (old, old, old))
        beside = codex.geometry().width()
        self.assertGreater(codex.pill.x(), codex.title.geometry().right())
        seen = set()
        # Without system fonts every letter is a wide box, so stop where a status and its label can’t share a line.
        label = codex.primary.title
        needed = label.fontMetrics().horizontalAdvance(label.text()) + codex.pill.sizeHint().width() + 60
        for width in range(3000, max(940, 3 * needed + 28), -60):
            with self.subTest(width=width):
                self.show(grid, width, (old, fresh, old))
                for card in cards:
                    # Whole words, in the room they have, on one line or more.
                    for label in (card.title, card.subtitle):
                        self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()) if label.wordWrap()
                                                else label.fontMetrics().height())
                        if not label.wordWrap():
                            self.assertGreaterEqual(label.width(), label.fontMetrics().horizontalAdvance(label.text()))
                for card in (cards[0], cards[2]):
                    self.assertTrue(card.pill.isVisible())
                    self.assertGreaterEqual(card.pill.width(), card.pill.sizeHint().width())
                    spots = [QRect(part.mapTo(grid, QPoint(0, 0)), part.size())
                             for part in (card.pill, card.title, card.subtitle, card.primary.title)]
                    self.assertFalse(any(spots[0].intersects(other) for other in spots[1:]))
                # The readings stay level across the row, with or without a status.
                tops = {card.primary.value.mapTo(grid, card.primary.value.rect().topLeft()).y() for card in cards}
                self.assertEqual(1, len(tops))
                low = {card.pill.parentWidget() is card.primary for card in (cards[0], cards[2])}
                self.assertEqual(1, len(low))
                seen |= low
        self.assertEqual({False, True}, seen)
        self.show(grid, 3000, (old, old, old))
        self.assertEqual(beside, codex.width())
        self.assertIs(codex, codex.pill.parentWidget())

    def test_a_status_without_readings_has_its_own_line_when_needed(self):
        missing = ProviderView(empty_title="Install it", empty_detail="Then check again.", pill="Setup needed", tone="warning")
        grid, cards = self.row_of_cards()
        self.show(grid, 960, (ProviderView(empty_title="Ready", empty_detail="Check."), missing, missing))
        self.assertIs(cards[1].empty_top, cards[1].pill.parentWidget())
        self.assertTrue(cards[1].pill.isVisible() and cards[0].pill.isHidden())
        self.assertEqual(1, len({card.empty_top.height() for card in cards}))

    def test_an_older_day_gets_its_own_line_above_the_link(self):
        grid, (card, *_) = self.row_of_cards()
        view = ProviderView((WindowView("five_hour", 72, NOW + 900),), checked_at=NOW - 180_000, stale=True)
        for width, stacked in ((3000, False), (940, True), (3000, False)):
            with self.subTest(width=width):
                self.show(grid, width, (view, view, view))
                if not card.checked.wordWrap():
                    self.assertGreaterEqual(card.checked.width(),
                                            card.checked.fontMetrics().horizontalAdvance(card.checked.text()))
                self.assertEqual(stacked, card.checked.geometry().bottom() <= card.details.geometry().top())
                self.assertLess(card.details.x(), 40)

    def test_wrapped_notes_make_the_card_taller_instead_of_squeezing_it(self):
        grid, (card, *_) = self.row_of_cards()
        view = ProviderView((WindowView("five_hour", 72, NOW + 900), WindowView("weekly", 50, NOW + 90_000)), checked_at=NOW)
        self.show(grid, 960, (view, view, view))
        plain = card.minimumHeight()
        self.show(grid, 960, (replace(view, note="One long sentence that has to wrap. " * 8), view, view))
        self.assertGreater(card.minimumHeight(), plain)
        self.assertGreaterEqual(card.note.height(), card.note.heightForWidth(card.note.width()))
        self.show(grid, 960, (view, view, view))
        self.assertEqual(plain, card.minimumHeight())

    def test_strips_stack_and_wrap_instead_of_cutting(self):
        from sentinel.provider_view import UsageStrip
        strip = UsageStrip("partner", "Antigravity partner models", "Claude & GPT via Google · Older reading", "partner")
        strip.setStyleSheet(desktop_stylesheet())
        self.addCleanup(strip.close)
        strip.show()
        for width in (2400, 1200, 800, 600, 460):
            strip.resize(width, 60)
            strip.present("100% remaining", "Weekly 97% left")
            settle()
            with self.subTest(width=width):
                for label in (strip.title, strip.detail):
                    if label.wordWrap():
                        self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
                    else:
                        self.assertGreaterEqual(label.width(), label.fontMetrics().horizontalAdvance(label.text()))
                for label in (strip.value, strip.second):
                    self.assertGreaterEqual(label.width(), label.fontMetrics().horizontalAdvance(label.text()))

    def test_a_strip_is_no_taller_after_it_was_narrow(self):
        from sentinel.provider_view import UsageStrip
        page = QWidget()
        page.setStyleSheet(desktop_stylesheet())
        self.addCleanup(page.close)
        strip = UsageStrip("partner", "Antigravity partner models", "Claude & GPT via Google · Older reading", "partner")
        strip.setParent(page)
        page.show()
        heights = []
        # A page passes through very small widths while it is put together.
        for width in (2400, 100, 2400):
            strip.resize(width, 60)
            strip.present("100% remaining", "Weekly 97% left")
            settle()
            heights.append(strip.minimumHeight())
        self.assertGreater(heights[1], heights[0] + 60)
        self.assertEqual(heights[0], heights[2])

    def test_the_reading_shrinks_until_it_fits_the_card(self):
        for number in (72, 99.9, 100):
            view = ProviderView((WindowView("five_hour", number, NOW + 6_120),), checked_at=NOW)
            for width in range(460, 299, -20):  # no window makes a card narrower
                card = UsageCard("agy", "Antigravity", "Gemini", "layers")
                card.setStyleSheet(desktop_stylesheet())
                self.addCleanup(card.close)
                card.resize(width, 420)
                card.present(view, now=NOW)
                value, room = card.primary.value, width - 54
                with self.subTest(number=number, width=width):
                    # Without system fonts every letter is a wide box, so only the smallest size can be asked for.
                    if QFontDatabase.families():
                        self.assertLessEqual(value.sizeHint().width(), room)
                    else:
                        self.assertLessEqual(card.primary.number_px, 46)

    def test_cards_in_a_row_stay_level_at_every_width_in_every_language(self):
        if not QFontDatabase.families():
            self.skipTest("Needs real letter widths")
        fresh = ProviderView((WindowView("five_hour", 72, NOW + 6_120), WindowView("weekly", 83, NOW + 300_000)), checked_at=NOW)
        old = replace(fresh, stale=True)
        for language in LANGUAGE_CODES:
            with patch.object(i18n, "_language", language):
                grid, cards = self.row_of_cards()
                # Three columns can't share every width evenly, so step through each remainder.
                for width in range(931, 1100, 2 if language == "fr" else 17):
                    self.show(grid, width, (fresh, old, old))
                    with self.subTest(language=language, width=width):
                        for part in ("title", "value", "countdown"):
                            tops = {getattr(card.primary, part).mapTo(grid, QPoint(0, 0)).y() for card in cards}
                            self.assertEqual(1, len(tops), part)
                        self.assertEqual(1, len({card.title.font().pixelSize() for card in cards}))


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = AppStateStore(Path(directory.name) / "state.json")
        state = ProviderViewState.waiting("codex", "Codex", installed=True, runtime_identity="runtime:1")
        self.provider = desktop_fixtures.FakeProvider(state)
        self.controller = ApplicationController([self.provider], self.store)
        self.controller.start()
        self.window = MainWindow(
            self.controller, {"codex": self.provider}, desktop_fixtures.FakeStartup(), confirm_enable=lambda: True,
            confirm_bootstrap=lambda: True, platform_name="Windows")
        self.addCleanup(self.window.close)
        self.window.thread_pool = desktop_fixtures.FakeThreadPool()
        self.begin = {}
        for key, reader in (("agy", self.window.antigravity), ("claude", self.window.claude)):
            patched = patch.object(reader, "_begin")
            self.begin[key] = patched.start()
            self.addCleanup(patched.stop)

    def turn_on(self, *keys):
        for key in keys:
            self.window.provider_settings[key]["toggle"].click()
            reader = self.window.antigravity if key == "agy" else self.window.claude
            reader.cancel()
        self.window.resize(1400, 900)
        self.window.show()
        settle()

    def test_a_page_is_as_wide_with_a_scroll_bar_as_without(self):
        # Otherwise a page that is shorter when narrower keeps adding and removing the bar.
        self.turn_on("agy", "claude")
        scrolled = []
        for index in range(self.window.pages.count()):
            self.window.show_page(index)
            page = self.window.pages.currentWidget()
            widths, scrolls = [], []
            for height in (560, 4000):
                self.window.resize(1100, height)
                settle()
                widths.append(page.content.width())
                scrolls.append(page.verticalScrollBar().maximum() > 0)
                self.assertEqual(scrolls[-1], page.verticalScrollBar().isEnabled())
            scrolled.append(scrolls)
            with self.subTest(page=index):
                self.assertEqual(widths[0], widths[1])
        self.assertIn([True, False], scrolled)

    def test_a_schedule_row_keeps_its_words_when_the_window_shrinks_on_another_page(self):
        self.turn_on("agy", "claude")
        controls = self.window.agy_controls
        controls.supported, controls.reset = True, int(time.time() + 9_100)
        controls.last = StartRecord(time.time() - 8_900, "scheduled", "verified", controls.reset)
        self.controller.settings = replace(self.controller.settings, agy_schedule=AgySchedule(True, "weekly"))
        controls.render()
        for view, width in (("agy", 1366), ("overview", 720), ("agy", 720), ("overview", 1366), ("agy", 1366), ("agy", 720)):
            self.window.show_dashboard_view(view)
            self.window.resize(width, 900)
            settle()
            for row in self.window.dashboard_views[view].findChildren(ScheduleRow):
                with self.subTest(view=view, width=width, row=row.name.text()):
                    self.assertEqual(row.contentsRect(), row.box.geometry())
                    for label in (row.text, row.detail, row.last):
                        if label.isVisible():
                            self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
                    self.assertGreaterEqual(row.edit.height(), row.edit.fontMetrics().height())

    def test_the_keyboard_goes_down_the_dashboard_in_the_order_it_is_read(self):
        self.turn_on("agy", "claude")
        self.window.show_dashboard_view("overview")
        settle()
        overview, seen, widget = self.window.overview, [], self.window.overview
        for _ in range(400):
            widget = widget.nextInFocusChain()
            seen.append(widget)
        stops = [*(card.details for card in overview.cards.values()), overview.schedules.check_line,
                 *(row.edit for row in overview.rows.values())]
        self.assertEqual(sorted(stops, key=seen.index), stops)

    def test_codex_alone_keeps_its_own_page(self):
        self.window.show()
        self.window.show_dashboard_view("claude")
        self.assertEqual("codex", self.window.dashboard_view)
        self.assertTrue(self.window.codex_panel.isVisible())
        self.assertTrue(self.window.add_provider_button.isVisible())
        self.assertFalse(self.window.back_button.isVisible())
        self.window.add_provider_button.click()
        self.assertEqual(1, self.window.pages.currentIndex())

    def test_turning_one_on_checks_it_once_and_changes_nothing_else(self):
        before = self.store.load()
        self.window.refresh_clock()
        for begin in self.begin.values():
            begin.assert_not_called()
        self.turn_on("claude")
        self.begin["claude"].assert_called_once()
        self.begin["agy"].assert_not_called()
        self.assertEqual(replace(before, claude_enabled=True), self.store.load())
        self.assertEqual((0, 0), (self.provider.action_calls, self.provider.sync_calls))
        self.assertEqual("overview", self.window.dashboard_view)
        self.assertEqual(2, len(self.window.overview.grid.cards))
        self.window.refresh_clock()
        self.begin["claude"].assert_called_once()
        self.window.provider_settings["claude"]["toggle"].click()
        self.assertEqual(before, self.store.load())
        self.assertEqual("codex", self.window.dashboard_view)

    def test_background_checks_are_a_separate_choice(self):
        self.turn_on("agy")
        self.window.provider_settings["agy"]["background"].click()
        saved = self.store.load()
        self.assertTrue(saved.antigravity_background)
        self.assertFalse(saved.automation_enabled or saved.claude_background)
        self.assertEqual(0, saved.monitoring.interval_minutes)
        self.window.provider_settings["agy"]["toggle"].click()
        self.assertFalse(self.store.load().antigravity_background)
        self.window.provider_settings["agy"]["toggle"].click()
        self.assertFalse(self.window.provider_settings["agy"]["background"].isChecked())

    def test_refresh_all_reads_each_one_even_when_one_fails(self):
        self.turn_on("agy", "claude")
        for begin in self.begin.values():
            begin.reset_mock()
        self.begin["agy"].side_effect = self.window.antigravity._fail
        with patch.object(self.window, "_start_monitor_read") as codex:
            self.window.refresh_all_button.click()
        codex.assert_called_once_with("snapshot")
        for begin in self.begin.values():
            begin.assert_called_once()
        settle()
        self.assertFalse(self.window.refresh_all_button.isEnabled())
        self.window.claude.present((Bucket("5h", 64, time.time() + 900, "Claude"),), time.time())
        settle()
        self.assertTrue(self.window.refresh_all_button.isEnabled())
        self.assertTrue(self.window.overview.cards["claude"].readings.isVisible())
        self.assertTrue(self.window.overview.cards["agy"].empty.isVisible())

    def test_one_reading_reaches_every_surface_and_clocks_stay_apart(self):
        now = time.time()
        shell = DesktopShell(self.window)
        self.addCleanup(shell.tray.hide)
        self.assertFalse(shell.refresh_action.isVisible())
        self.turn_on("agy", "claude")
        self.window.show_mini_usage()
        self.window.antigravity.present((
            Bucket("5h", 99.8733, now + 4 * 3600, "Gemini"), Bucket("weekly", 50, now + 90_000, "Gemini"),
            Bucket("5h", 100, None, "Claude / GPT")), now)
        self.window.claude.present((Bucket("5h", 64, now + 3600, "Claude"),), now)
        settle()
        self.assertIn("99.9%", shell.provider_lines["agy"].text())
        self.assertIn("100%", shell.provider_lines["partner"].text())
        self.assertIn("64%", shell.provider_lines["claude"].text())
        self.assertIn("Resets in 4h", self.window.overview.cards["agy"].primary.countdown.text())
        self.assertIn("Resets in 1h", self.window.overview.cards["claude"].primary.countdown.text())
        self.assertEqual("100% remaining", self.window.overview.partner.value.text())
        self.assertIn("64%", self.window.mini_usage_window.provider_panels["claude"].amount.text())
        self.window.antigravity.present((*self.window.antigravity.buckets[:2],
                                         Bucket("5h", 0, now + 4 * 3600, "Claude / GPT"),
                                         Bucket("weekly", 50, now + 90_000, "Claude / GPT")), now)
        settle()
        self.assertIn("Resets in", self.window.overview.partner.second.text())
        self.window.antigravity.present((*self.window.antigravity.buckets[:2], Bucket("5h", 100, None, "Claude / GPT")), now)
        settle()
        self.window.overview.partner.clicked.emit()
        self.assertEqual("agy", self.window.dashboard_view)
        self.assertEqual("No window running", self.window.partner_card.primary.countdown.text())
        self.window.back_button.click()
        self.assertEqual("overview", self.window.dashboard_view)
        self.window.refresh_clock(now=now + 5 * 3600)
        self.assertEqual("This window has reset", self.window.overview.cards["claude"].primary.countdown.text())

    def test_low_allowance_alert_covers_every_provider_once(self):
        self.turn_on("agy", "claude")
        self.window.monitor_notifications_available = True
        shown = []
        self.window.notification_requested.connect(lambda *text: shown.append(text))
        now = time.time()
        low = (Bucket("5h", 12, now + 9_000, "Claude"), Bucket("weekly", 80, now + 90_000, "Claude"))
        self.window.claude.present(low, now)
        self.assertEqual([], shown)
        self.controller.set_monitoring(replace(self.store.load().monitoring, low_allowance=20))
        for drift in (0, 4, -7):
            self.window.claude.present((replace(low[0], reset_at=low[0].reset_at + drift), low[1]), now)
        self.window.antigravity.present((Bucket("5h", 100, None, "Gemini"), Bucket("5h", 9, now + 9_000, "Claude / GPT")), now)
        self.assertEqual([("Claude allowance is low", "5-hour window · 12% left"),
                          ("Antigravity partner models allowance is low", "5-hour window · 9% left")], shown)

    def test_one_button_fixes_whatever_stopped_the_check(self):
        self.turn_on("agy", "claude")
        with patch("sentinel.agy_usage.find_agy_executable", return_value=None):
            self.begin["agy"].side_effect = lambda: type(self.window.antigravity)._begin(self.window.antigravity)
            self.window._provider_action("agy")
        settle()
        card = self.window.overview.cards["agy"]
        self.assertEqual("Get the Antigravity CLI", card.action.text())
        with patch("sentinel.desktop.QDesktopServices.openUrl") as opened:
            card.action.click()
        self.assertEqual("https://antigravity.google/docs/install/", opened.call_args.args[0].toString())
        settle()
        self.assertEqual("Check now", card.action.text())
        from sentinel.claude_usage import problem_for
        self.window.claude.fail(problem_for("sign_in_required"))
        settle()
        if self.window.claude_controls.can_sign_in:
            with patch.object(self.window.claude_controls, "sign_in") as sign_in:
                self.window.overview.cards["claude"].action.click()
            sign_in.assert_called_once()

    def test_schedules_are_rows_with_their_own_controls(self):
        self.turn_on("agy", "claude")
        rows = self.window.overview.rows
        self.assertTrue(all(row.isVisible() for row in rows.values()))
        self.assertTrue(all(row.pill.text() == "Off" for row in rows.values()))
        if not self.window.agy_controls.supported:
            return
        self.controller.set_agy_schedule(AgySchedule(True, "daily", account_tag="a" * 64))
        self.window.agy_controls.changed()
        self.assertEqual(["Off", "On"], [rows[key].pill.text() for key in ("codex", "agy")])
        rows["agy"].action.click()
        self.assertEqual("Paused", rows["agy"].pill.text())
        self.assertEqual("Off", rows["codex"].pill.text())
        self.assertFalse(self.store.load().automation_enabled)

    def test_claude_is_read_only(self):
        """Even a saved schedule can't send, and nothing on screen offers one."""
        self.turn_on("agy", "claude")
        controls = self.window.claude_controls
        self.controller.set_claude_schedule(AgySchedule(True, "continuous", account_tag="a" * 64))
        with patch("sentinel.claude_controls.ClaudeCli") as cli:
            controls.changed()
            controls.evaluate()
            controls.run("bootstrap")
        cli.assert_not_called()
        self.assertIsNone(controls.active)
        self.assertEqual([], controls.rows)
        self.assertEqual({"codex", "agy"}, set(self.window.overview.rows))
        self.assertNotIn("claude", self.window.start_history.filters)
        self.window.show_start_history("claude")
        self.assertTrue(self.window.start_history.filters["all"].isChecked())
        self.window.show_provider_settings()
        settle()
        parts = self.window.provider_settings["claude"]
        self.assertTrue(parts["check"].isVisible())
        self.assertFalse(parts["schedule"].isVisible())

    def test_history_lists_every_provider_and_survives_one_bad_file(self):
        self.turn_on("agy", "claude")
        self.window.agy_controls.history.path.write_text("damaged", encoding="utf-8")
        self.window.show_start_history("agy")
        self.assertEqual(self.window.HISTORY_PAGE, self.window.pages.currentIndex())
        self.assertTrue(self.window.start_history.filters["agy"].isChecked())
        self.assertEqual(["Gemini"], self.window.start_history.rows()[1])
        self.window.start_history.select("all")
        self.assertEqual(([], ["Gemini"]), self.window.start_history.rows())

    def test_layout_holds_from_narrow_to_wide(self):
        self.turn_on("agy", "claude")
        now = time.time()
        self.window.monitor_snapshot = snapshot(now)
        self.window.antigravity.present((Bucket("5h", 99.9, now + 9_000), Bucket("weekly", 50, now + 90_000),
                                         Bucket("5h", 100, None, "Claude / GPT")), now)
        self.window.claude.present((Bucket("5h", 64, now + 9_000, "Claude"), Bucket("weekly", 71, now + 90_000, "Claude")), now)
        for view in ("overview", "agy", "claude", "codex"):
            self.window.show_dashboard_view(view)
            for width in (1672, 1040, 720, 1040):
                with self.subTest(view=view, width=width):
                    self.window.resize(width, 900)
                    settle()
                    self.assertEqual(width, self.window.width())
                    self.assertEqual(0, self.window.pages.widget(0).horizontalScrollBar().maximum())


class AntigravityTransportTests(unittest.TestCase):
    def setUp(self):
        from sentinel.agy_usage import AntigravityReader
        self.app = QApplication.instance() or QApplication([])
        self.reader = AntigravityReader(True)

    def test_real_process_with_a_synthetic_cli(self):
        report = {"status": "SUCCESS", "command": {"data": {"groups": [
            {"name": "Gemini Models", "buckets": [{"window": "5h", "remaining_fraction": 0.63}]}]}}}
        real_start, calls = QProcess.start, []

        def simulate(process, _executable, args):
            calls.append(args)
            output = "1.5.31" if args == ["--version"] else json.dumps(report)
            return real_start(process, sys.executable, ["-I", "-c", f"print({output!r})"])

        with patch("sentinel.agy_usage.find_agy_executable", return_value=sys.executable), \
                patch.object(QProcess, "start", simulate):
            self.reader.check()
            self.reader.check()
            deadline = time.monotonic() + 8
            while self.reader.busy and time.monotonic() < deadline:
                QTest.qWait(10)
        self.assertEqual([["--version"], ["usage", "--json"]], calls)
        self.assertEqual(63, self.reader.view(time.time()).windows[0].remaining)
        self.assertIsNone(self.reader.process)

    def test_turning_off_stops_the_process_and_ignores_its_answer(self):
        with patch("sentinel.agy_usage.find_agy_executable", return_value="agy"), patch.object(self.reader, "_start") as start:
            self.reader.check()
            start.assert_called_once_with(["--version"])
            late = self.reader.process = MagicMock()
            self.reader.set_enabled(False)
            late.kill.assert_called_once()
            self.reader.set_enabled(True)
            self.reader._finish(late, 0, QProcess.ExitStatus.NormalExit, ["usage", "--json"])
            late.readAllStandardOutput.assert_not_called()
        self.assertEqual((), self.reader.buckets)


if __name__ == "__main__":
    unittest.main()

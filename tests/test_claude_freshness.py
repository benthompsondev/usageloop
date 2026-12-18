"""Claude Code sometimes shows saved numbers instead of fresh ones. They must not pass as fresh."""

from datetime import datetime, timezone
import json
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from sentinel.agy import Bucket
from sentinel.agy_trigger import AgyBlocked as Blocked
from sentinel.claude_cli import ClaudeReading, parse_usage

NOW = 1_800_000_000.0
BREAKDOWN = ("What's contributing to your usage?\nApproximate · sessions on this machine only · shares overlap\n\n"
             "Last 24h · 40 requests · 1 session\n  60%  Start fresh when you switch tasks · run /clear\n"
             "  Top skills: /sample-skill 12%\n  Top MCP servers: sample-server 3%")


def iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat()


def usage(note="", *, breakdown=BREAKDOWN, content=None, limits=True):
    """/usage output in the shape Claude Code prints it, with an optional note above the numbers."""
    text = ("You are currently using your subscription to power your Claude Code usage\n\n"
            + (note + "\n" if note else "")
            + "Current session: 36% used · resets 10:30am (UTC)\n"
            + "Current week (all models): 12% used · resets Jan 20, 9am (UTC)\n\n" + breakdown)
    rows = [{"kind": "session", "percent": 36, "resets_at": iso(NOW + 9_000)},
            {"kind": "weekly_all", "percent": 12, "resets_at": iso(NOW + 400_000)}]
    report = {"rate_limits": {"limits": rows, "extra_usage": {"is_enabled": False}} if limits else None}
    lines = [{"type": "system", "subtype": "init", "apiKeySource": "none"},
             {"type": "assistant", "usage_report": report, "local_command_run": {"command": "usage", "args": ""},
              "message": {"model": "<synthetic>", "role": "assistant",
                          "content": [{"type": "text", "text": text}] if content is None else content(text)}},
             {"type": "result", "subtype": "success", "is_error": False, "num_turns": 0, "total_cost_usd": 0,
              "result": text}]
    return "\n".join(map(json.dumps, lines)).encode()


FRESH = (Bucket("5h", 64.0, NOW + 9_000, "Claude"), Bucket("weekly", 88.0, NOW + 400_000, "Claude"))
# Notes found in Claude Code 2.1.347 to 2.1.351, plus the rate-limit wording older builds used.
NOTES = ("Showing last-known usage", "Couldn't refresh usage data", "Couldn’t refresh usage data",
         "Current session (couldn't refresh)", "Usage data (rate limited until 3:14am)",
         "requests temporarily limited · try again in a moment", "SHOWING LAST-KNOWN USAGE")


class UsageReportTests(unittest.TestCase):
    def assertStale(self, output):
        with self.assertRaises(Blocked) as raised:
            parse_usage(output, NOW)
        self.assertEqual(("usage_unavailable", "stale"), (str(raised.exception), raised.exception.detail))

    def test_a_fresh_report_reads_normally(self):
        self.assertEqual((FRESH, False), parse_usage(usage(), NOW))

    def test_saved_or_rate_limited_numbers_are_not_read_as_fresh(self):
        for note in NOTES:
            with self.subTest(note=note):
                self.assertStale(usage(note))

    def test_notes_count_however_the_text_is_split(self):
        self.assertStale(usage("Showing last-known usage", content=lambda text: text))
        self.assertStale(usage("Showing last-known usage", content=lambda text: [
            {"type": "text", "text": part} for part in text.split("\n\n")]))

    def test_names_in_the_breakdown_are_not_notes(self):
        breakdown = BREAKDOWN + "\n  Top plugins: Showing last-known usage 2%, temporarily limited 1%"
        self.assertEqual(FRESH, parse_usage(usage(breakdown=breakdown), NOW)[0])

    def test_missing_reports_are_not_mistaken_for_saved_ones(self):
        for output, reason in ((usage(limits=False), "usage_unavailable"),
                               (b'{"type": "result", "num_turns": 0}', "usage_unrecognized")):
            with self.subTest(reason=reason), self.assertRaises(Blocked) as raised:
                parse_usage(output, NOW)
            self.assertEqual((reason, ""), (str(raised.exception), raised.exception.detail))

    def test_a_report_with_no_text_still_reads(self):
        self.assertEqual(FRESH, parse_usage(usage(content=lambda _text: None), NOW)[0])


class ReaderTests(unittest.TestCase):
    def setUp(self):
        from PySide6.QtWidgets import QApplication
        from sentinel.claude_usage import ClaudeReader
        self.app = QApplication.instance() or QApplication([])
        self.reader = ClaudeReader(True)

    def finish(self, outcome):
        stop = self.reader.stop = object.__new__(type("Stop", (), {"set": lambda self: None}))
        self.reader._finished(stop, outcome, "2.1.351")

    def test_the_last_reading_keeps_its_own_time_until_a_fresh_one(self):
        self.reader.deliver(ClaudeReading(FRESH, NOW, "pro", "a" * 64, False))
        self.finish(Blocked("usage_unavailable", detail="stale"))
        view = self.reader.view(NOW + 300)
        self.assertEqual((FRESH, NOW), (self.reader.buckets, view.checked_at))
        self.assertIn("couldn’t get fresh numbers", view.note)
        self.assertNotIn("connection", view.note)
        # Past 15 minutes the card says the numbers are old, as for any missed check.
        self.assertTrue(self.reader.view(NOW + 16 * 60).stale)

        newer = (Bucket("5h", 51.0, NOW + 9_000, "Claude"), Bucket("weekly", 85.0, NOW + 400_000, "Claude"))
        self.reader.deliver(ClaudeReading(newer, NOW + 1_200, "pro", "a" * 64, False))
        view = self.reader.view(NOW + 1_260)
        self.assertEqual((newer, NOW + 1_200, "", False), (self.reader.buckets, view.checked_at, view.note, view.stale))

    def test_a_first_read_with_saved_numbers_asks_for_no_setup(self):
        self.finish(Blocked("usage_unavailable", detail="stale"))
        view = self.reader.view(NOW)
        self.assertEqual(("Couldn’t get fresh numbers", ""), (view.empty_title, view.pill))
        self.assertEqual((), self.reader.buckets)

    def test_other_failures_keep_their_own_words(self):
        self.reader.deliver(ClaudeReading(FRESH, NOW, "pro", "a" * 64, False))
        self.finish(Blocked("usage_unavailable"))
        self.assertIn("connection", self.reader.view(NOW + 60).note)


if __name__ == "__main__":
    unittest.main()

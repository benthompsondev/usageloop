"""Sanitized Gemini fixture adapted from dongyue-19's #14."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sentinel.agy import Bucket, MINIMUM_VERSION, find_agy_executable, parse_usage_payload, parse_version
from sentinel.app_state import AppStateStore


def report(*buckets, status="SUCCESS", duplicate=False):
    group = {"name": "Gemini Models", "buckets": buckets}
    other = {"name": "Claude and GPT models", "buckets": [{"window": "5h"}]}
    return json.dumps({"status": status, "command": {"data": {
        "groups": [other, group] + ([group] if duplicate else [])}}}).encode()


FIVE = {"window": "5h", "remaining_fraction": 0, "reset_time": "2030-01-01T00:00:00Z"}
WEEK = {"window": "weekly", "remaining_fraction": 0.65}


class GeminiQuotaTests(unittest.TestCase):
    def test_group_and_period_selection_keeps_zero_and_missing_distinct(self):
        weekly = Bucket("weekly", 65, None)
        self.assertEqual((weekly,), parse_usage_payload(report(WEEK), 1))
        self.assertEqual((Bucket("5h", 0, 1893456000), weekly),
                         parse_usage_payload(report(WEEK, FIVE), 1))

    def test_bad_data_cannot_become_an_available_window(self):
        for output in (b"invalid", b"null", report(), report(WEEK, duplicate=True),
                       report(WEEK, status="ERROR"), report(FIVE, FIVE),
                       report(dict(FIVE, reset_time="2020-01-01T12:34:00")),
                       report(dict(FIVE, reset_time="1970-01-01T00:00:00Z")),
                       *(report(dict(WEEK, remaining_fraction=v))
                         for v in (True, "", None, -1, 1.1, float("nan")))):
            with self.subTest(output=output), self.assertRaises(ValueError):
                parse_usage_payload(output, 1)

    def test_partner_periods_are_independent_and_optional(self):
        payload = json.loads(report(FIVE, WEEK))
        partner = payload["command"]["data"]["groups"][0]
        partner["buckets"] = [dict(WEEK, remaining_fraction=0), dict(window="5h", remaining_fraction=1)]
        both = parse_usage_payload(json.dumps(payload).encode(), 1)
        self.assertEqual([("Gemini", 0), ("Gemini", 65), ("Claude / GPT", 100),
                          ("Claude / GPT", 0)], [(b.group, b.remaining) for b in both])
        self.assertIsNone(both[2].countdown(1))
        self.assertEqual(1893455999, both[0].countdown(1))
        partner["buckets"].append(dict(WEEK, remaining_fraction=0.9))
        self.assertEqual(both[:3], parse_usage_payload(json.dumps(payload).encode(), 1))
        payload["command"]["data"]["groups"].pop()
        self.assertEqual(both[2:3], parse_usage_payload(json.dumps(payload).encode(), 1))

    def test_full_moving_deadlines_do_not_start_a_clock(self):
        for now in (1893438000, 1893438052):
            bucket, = parse_usage_payload(report(dict(FIVE, remaining_fraction=1)), now)
            self.assertIsNone(bucket.countdown(now))
        self.assertEqual((Bucket("weekly", 65, None),), parse_usage_payload(report(WEEK, FIVE), 1893456000))

    def test_cli_contract(self):
        for current in (b"1.5.22\n", b"1.5.32", b"1.6.0-beta", b"2.0.0"):
            self.assertGreaterEqual(parse_version(current), MINIMUM_VERSION)
        self.assertLess(parse_version(b"1.5.21"), MINIMUM_VERSION)
        self.assertIsNone(parse_version(b"pretend 1.6.0"))

    def test_no_shell_wrappers_or_relative_search_path(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "LOCALAPPDATA": tmp, "HOME": tmp, "PATH": os.pathsep.join(["", ".", tmp])
        }):
            for name in ("agy.cmd", "agy.bat"):
                (Path(tmp) / name).touch()
            self.assertIsNone(find_agy_executable())
            executable = Path(tmp) / ("agy.exe" if os.name == "nt" else "agy")
            executable.touch(mode=0o700)
            self.assertEqual(executable.resolve(), find_agy_executable())

    def test_legacy_or_invalid_settings_never_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = AppStateStore(Path(tmp) / "state.json")
            self.assertFalse(store.load().antigravity_enabled)
            for value in (None, False, 1, "true", {}, []):
                store.path.write_text(json.dumps({"settings": {
                    "automation_enabled": True, "antigravity_enabled": value}}))
                self.assertFalse(store.load().antigravity_enabled)
                self.assertTrue(store.load().automation_enabled)

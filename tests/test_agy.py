import json
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from sentinel.agy import (
    AGY_MODEL,
    AgyBucket,
    AgyGroupState,
    AgyModel,
    AgyRuntime,
    AgyUsageReport,
    group_to_snapshot,
    parse_stream_events,
    parse_usage_payload,
    require_fixed_model,
)
from sentinel.agy_runtime import AgyOperationRunner, _state_from_snapshot
from sentinel.agy_activity import read_agy_activity
from sentinel.classifier import Classification


def runtime() -> AgyRuntime:
    return AgyRuntime(Path("agy.exe"), "1.5.27", "test")


def usage_payload(reset_time="2030-01-01T00:00:00Z", remaining=0.01):
    return {
        "status": "SUCCESS",
        "command": {
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "description": "Models within this group: Gemini 4 Hydrogen",
                        "buckets": [
                            {
                                "id": "gemini-weekly",
                                "name": "Weekly Limit Remaining",
                                "window": "weekly",
                                "remaining_fraction": 0.65,
                                "reset_time": "2030-01-06T00:00:00Z",
                            },
                            {
                                "id": "gemini-5h",
                                "name": "Five Hour Limit Remaining",
                                "window": "5h",
                                "remaining_fraction": remaining,
                                **({"reset_time": reset_time} if reset_time else {}),
                            },
                        ],
                    },
                    {
                        "name": "Claude and GPT models",
                        "buckets": [
                            {"id": "3p-5h", "name": "Five Hour Limit Remaining", "window": "5h", "remaining_fraction": 1}
                        ],
                    },
                ]
            }
        },
    }


class AgyActivityTests(unittest.TestCase):
    def test_aggregates_recent_completed_records_without_counting_mirrors_or_cache(self):
        now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc).timestamp()
        record = {
            "type": "PLANNER_RESPONSE", "status": "DONE", "step_index": 1,
            "created_at": "2026-12-10T00:30:00+08:00",
            "input_tokens": 11, "output_tokens": 4, "cache_read_tokens": 900,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def write(surface, session, filename, *rows):
                path = root / surface / "brain" / session / ".system_generated" / "logs" / filename
                path.parent.mkdir(parents=True, exist_ok=True)
                lines = [json.dumps(row) for row in rows] + ['{"truncated":']
                path.write_text("\n".join(lines), encoding="utf-8")

            write("antigravity", "shared", "transcript.jsonl", record, record,
                  dict(record, type="CHECKPOINT", step_index=2, input_tokens=8),
                  dict(record, step_index=3, input_tokens=True),
                  dict(record, step_index=4, status="RUNNING"),
                  dict(record, step_index=5, created_at="2026-11-25T23:59:59Z"))
            write("antigravity", "shared", "transcript_full.jsonl", record)
            write("antigravity-cli", "shared", "transcript.jsonl", record)
            write("antigravity-cli", "another", "transcript_full.jsonl",
                  dict(record, created_at="2026-12-10T02:00:00Z", input_tokens=18))
            activity = read_agy_activity(now=now, gemini_root=root)

        self.assertIsNone(activity.lifetime_tokens)
        self.assertEqual(14, len(activity.days))
        self.assertEqual(((date(2026, 12, 9), 27), (date(2026, 12, 10), 22)), activity.days[-2:])
        self.assertTrue(all(amount is None for _, amount in activity.days[:-2]))

    def test_empty_local_history_does_not_report_zero_activity(self):
        with tempfile.TemporaryDirectory() as directory:
            activity = read_agy_activity(now=20_000, gemini_root=Path(directory))
        self.assertIsNone(activity.days)


class AgyUsageParsingTests(unittest.TestCase):
    def test_parses_active_gemini_window_and_ignores_other_groups(self):
        report = parse_usage_payload(usage_payload(), observed_at=1.0, runtime=runtime())
        self.assertEqual(report.gemini.state, "ACTIVE")
        self.assertEqual(report.gemini.used_percent, 99)
        self.assertEqual(report.gemini.weekly_used_percent, 35)
        self.assertIsNotNone(report.gemini.five_hour.reset_at)

    def test_unset_five_hour_reset_is_not_started(self):
        report = parse_usage_payload(usage_payload(reset_time=None, remaining=1.0), observed_at=1.0, runtime=runtime())
        self.assertEqual(report.gemini.state, "NOT_STARTED")
        self.assertIsNone(report.gemini.five_hour.reset_at)

    def test_weekly_protection_wins_over_active_five_hour(self):
        payload = usage_payload()
        payload["command"]["data"]["groups"][0]["buckets"][0]["remaining_fraction"] = 0.0
        report = parse_usage_payload(payload, observed_at=1.0, runtime=runtime())
        self.assertEqual(report.gemini.state, "WEEKLY_PROTECTED")

    def test_fixed_model_is_required(self):
        models = (AgyModel("gemini-4-hydrogen-medium", "Gemini 4 Hydrogen (Medium)"),)
        self.assertEqual(require_fixed_model(models).model_id, AGY_MODEL)
        with self.assertRaises(Exception):
            require_fixed_model((AgyModel("gemini-4-neon-medium", "Gemini 4 Neon (Medium)"),))


class AgyClassificationTests(unittest.TestCase):
    def report(self, *, observed_at: float, reset_at: float, state: str = "ACTIVE") -> AgyUsageReport:
        five_hour = AgyBucket(
            "gemini-5h",
            "Five Hour Limit Remaining",
            "5h",
            1.0,
            "fixture",
            reset_at,
            0,
        )
        weekly = AgyBucket(
            "gemini-weekly",
            "Weekly Limit Remaining",
            "weekly",
            0.58,
            "fixture",
            observed_at + 7 * 24 * 60 * 60,
            42,
        )
        group = AgyGroupState(
            "Gemini Models",
            "Models share this group",
            five_hour,
            weekly,
            state,
            "fixture",
            observed_at,
        )
        return AgyUsageReport(observed_at, runtime(), group, {})

    def test_sliding_placeholder_is_persisted_as_unanchored_not_active(self):
        report = self.report(observed_at=1_000, reset_at=19_000)

        state = _state_from_snapshot(
            group_to_snapshot(report.gemini),
            installed=True,
            runtime_identity="agy:1.5.27:test",
            runtime_version="1.5.27",
            report=report,
            classification_state="UNANCHORED",
        )

        self.assertEqual("UNANCHORED", state.quota_state)
        self.assertEqual("Waiting", state.status)
        self.assertEqual(19_000, state.reset_at)
        self.assertIsNone(state.last_verified_at)

    def test_verification_rejects_a_sliding_placeholder_even_if_it_looks_active(self):
        reports = [self.report(observed_at=1_000 + index * 10, reset_at=19_000 + index * 10)
                   for index in range(4)]
        runner = object.__new__(AgyOperationRunner)

        result = runner._verify_window(
            reports,
            1_000,
            Classification("UNANCHORED", "high", "fixture", {}),
        )

        self.assertIsNone(result)

    def test_verification_accepts_a_fixed_absolute_reset(self):
        reports = [self.report(observed_at=1_000 + index * 10, reset_at=19_000)
                   for index in range(4)]
        runner = object.__new__(AgyOperationRunner)

        result = runner._verify_window(
            reports,
            1_000,
            Classification("ANCHORED", "high", "fixture", {}),
        )

        self.assertIsNotNone(result)


class AgyStreamTests(unittest.TestCase):
    def test_success_stream_is_qualified(self):
        output = "\n".join([
            json.dumps({"event": "init", "init": {"cwd": ".", "tools": []}}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE", "text_delta": "OK"}}),
            json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "OK\n", "num_turns": 1, "usage": {"total_tokens": 10}}}),
        ])
        result = parse_stream_events(output, returncode=0)
        self.assertEqual(result.terminal_outcome, "headless_success")
        self.assertFalse(result.tools_detected)

    def test_tool_step_disqualifies_request(self):
        output = "\n".join([
            json.dumps({"event": "init", "init": {"cwd": ".", "tools": ["run_command"]}}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "run_command", "tool_info": {}}}),
            json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "OK", "num_turns": 1, "usage": {"total_tokens": 10}}}),
        ])
        result = parse_stream_events(output, returncode=0)
        self.assertTrue(result.tools_detected)
        self.assertEqual(result.terminal_outcome, "headless_tool_used")

    def test_bad_response_or_missing_usage_is_not_success(self):
        output = "\n".join([
            json.dumps({"event": "init", "init": {"cwd": ".", "tools": []}}),
            json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "not OK", "num_turns": 1}}),
        ])
        result = parse_stream_events(output, returncode=0)
        self.assertNotEqual(result.terminal_outcome, "headless_success")


if __name__ == "__main__":
    unittest.main()

from unittest.mock import patch
from sentinel.agy import AgyHeadlessRunner


class FakeProcess:
    returncode = 0
    def communicate(self, timeout=None):
        return (
            "\n".join([
                json.dumps({"event": "init", "init": {"cwd": ".", "tools": []}}),
                json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "OK", "num_turns": 1, "usage": {"total_tokens": 1}}}),
            ]),
            "",
        )


class AgyHeadlessRunnerTests(unittest.TestCase):
    def test_fixed_model_hidden_flags_and_devnull(self):
        with tempfile.TemporaryDirectory() as directory:
            calls = []
            def fake_popen(args, **kwargs):
                calls.append((args, kwargs))
                return FakeProcess()
            with patch("sentinel.agy.subprocess.Popen", side_effect=fake_popen):
                runner = AgyHeadlessRunner(runtime(), Path(directory), clock=lambda: 100.0)
                result = runner.run()
        self.assertTrue(result.request_possibly_sent)
        self.assertEqual(result.terminal_outcome, "headless_success")
        self.assertEqual(result.submitted_at, 100.0)
        args, kwargs = calls[0]
        self.assertIn("--model", args)
        self.assertEqual(args[args.index("--model") + 1], AGY_MODEL)
        self.assertIn("stream-json", args)
        self.assertNotIn("--dangerously-skip-permissions", args)
        self.assertEqual(kwargs["stdin"], __import__("subprocess").DEVNULL)
        self.assertEqual(kwargs["shell"], False)
        self.assertEqual(kwargs["cwd"], directory)

    def test_nonempty_workspace_sends_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "user-file"
            path.write_text("do not touch", encoding="utf-8")
            runner = AgyHeadlessRunner(runtime(), Path(directory))
            result = runner.run()
        self.assertFalse(result.request_possibly_sent)
        self.assertEqual(result.terminal_outcome, "workspace_unavailable")

"""Claude readings and starts, with an invented Claude Code throughout."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from sentinel import claude_cli
from sentinel.agy import Bucket
from sentinel.agy_schedule import AgySchedule
from sentinel.agy_trigger import AgyBlocked as Blocked
from sentinel.claude_cli import ClaudeCli, ClaudeReading, StartResult, parse_start, parse_usage
from sentinel.claude_runtime import ClaudeHistory, ClaudeOperationRunner
from sentinel.schedule import CONTINUOUS

NOW = 1_800_000_000.0
FIVE = 18_000


def iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat()


def limit(kind, percent, reset=None, **scope):
    return {"kind": kind, "percent": percent, "resets_at": reset, **({"scope": scope} if scope else {})}


def report(*limits, result=None, source="none", extra=False):
    lines = [{"type": "system", "subtype": "init", "apiKeySource": source},
             {"type": "assistant", "usage_report": {"rate_limits": {
                 "limits": list(limits), "extra_usage": {"is_enabled": extra}}}},
             {"type": "result", "subtype": "success", "is_error": False, "num_turns": 0, "total_cost_usd": 0, **(result or {})}]
    return "\n".join(map(json.dumps, lines)).encode()


class UsageReportTests(unittest.TestCase):
    def test_windows_become_what_is_left(self):
        buckets, extra = parse_usage(report(
            limit("weekly_all", 31, iso(NOW + 90_000)), limit("session", 36.5, iso(NOW + 9_000)),
            limit("weekly_scoped", 12, iso(NOW + 90_000), model={"display_name": "Opus"})), NOW)
        self.assertEqual((Bucket("5h", 63.5, NOW + 9_000, "Claude"), Bucket("weekly", 69.0, NOW + 90_000, "Claude"),
                          Bucket("weekly", 88.0, NOW + 90_000, "Opus")), buckets)
        self.assertFalse(extra)
        self.assertTrue(parse_usage(report(limit("session", 0), extra=True), NOW)[1])

    def test_unused_window_has_no_invented_reset(self):
        self.assertEqual((Bucket("5h", 100.0, None, "Claude"),), parse_usage(report(limit("session", 0)), NOW)[0])

    def test_rows_it_does_not_know_are_skipped(self):
        buckets, _ = parse_usage(report(
            limit("session", 5, iso(NOW + 60)), limit("monthly_future", 5), limit("weekly_all", 140),
            limit("weekly_all", True), limit("weekly_scoped", 3, None), "nonsense",
            limit("weekly_all", 9, "yesterday")), NOW)
        self.assertEqual(["5h"], [b.window for b in buckets])

    def test_anything_that_might_have_used_the_plan_is_refused(self):
        good = limit("session", 5, iso(NOW + 60))
        for output, reason in (
            (report(good, result={"num_turns": 1}), "usage_unrecognized"),
            (report(good, result={"total_cost_usd": 0.01}), "usage_unrecognized"),
            (report(good, source="ANTHROPIC_API_KEY"), "api_account"),
            (b"not json at all", "usage_unrecognized"),
            (report(), "usage_unavailable"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(Blocked, reason):
                parse_usage(output, NOW)

    def test_start_reply_reports_overage_and_one_turn(self):
        def reply(turns=1, overage=False):
            return "\n".join(map(json.dumps, (
                {"type": "rate_limit_event", "rate_limit_info": {
                    "isUsingOverage": overage, "unifiedWindows": {"five_hour": {"resetsAt": NOW + FIVE}}}},
                {"type": "result", "subtype": "success", "is_error": False, "num_turns": turns}))).encode()
        self.assertEqual(StartResult(True, NOW, NOW + FIVE, False), parse_start(reply(), 0, NOW))
        self.assertTrue(parse_start(reply(overage=True), 0, NOW).paid)
        self.assertFalse(parse_start(reply(turns=2), 0, NOW).ok)
        self.assertFalse(parse_start(reply(), 1, NOW).ok)

    def test_only_an_explicit_refusal_counts_as_not_sent(self):
        def reply(status, *more):
            return "\n".join(map(json.dumps, (*more, {
                "type": "result", "subtype": "success", "is_error": True, "num_turns": 1, "api_error_status": status}))).encode()
        for status, refused in ((401, "sign_in_required"), (403, "sign_in_required"), (404, "start_refused"),
                                (429, "start_refused"), (529, "start_refused"), (500, ""), (502, ""), (None, "")):
            with self.subTest(status=status):
                result = parse_start(reply(status), 1, NOW)
                self.assertEqual((False, refused), (result.ok, result.refused))
        failed = {"type": "assistant", "error": "rate_limit"}
        self.assertEqual("start_refused", parse_start(reply(429, failed), 1, NOW).refused)
        # Claude answered first, then failed. That message was accepted.
        self.assertEqual("", parse_start(reply(429, {"type": "assistant"}), 1, NOW).refused)
        self.assertEqual("", parse_start(b"", 1, NOW).refused)
        self.assertEqual("", parse_start(b"not json", 0, NOW).refused)

    def test_the_reply_says_whether_credits_are_switched_on(self):
        def reply(*infos):
            events = [{"type": "rate_limit_event", "rate_limit_info": info} for info in infos]
            done = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1}
            return "\n".join(map(json.dumps, (*events, done))).encode()
        warning = {"status": "allowed_warning", "rateLimitType": "seven_day", "overageEnabled": True,
                   "overageStatus": "rejected", "overageDisabledReason": "out_of_credits", "isUsingOverage": False}
        result = parse_start(reply(warning), 0, NOW)
        self.assertEqual((True, False, True), (result.ok, result.paid, result.credits_on))
        self.assertIs(False, parse_start(reply({**warning, "overageEnabled": False}), 0, NOW).credits_on)
        self.assertIsNone(parse_start(reply({"status": "allowed"}), 0, NOW).credits_on)
        self.assertTrue(parse_start(reply({**warning, "isUsingOverage": True}), 0, NOW).paid)

    def test_a_credits_required_stop_sent_nothing(self):
        lines = [{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "errorCode": "credits_required"}},
                 {"type": "result", "subtype": "success", "is_error": True, "num_turns": 1}]
        result = parse_start("\n".join(map(json.dumps, lines)).encode(), 1, NOW)
        self.assertEqual((False, "start_refused"), (result.ok, result.refused))

    def test_a_bigger_model_is_noticed(self):
        def reply(*models):
            return json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 1,
                               "modelUsage": {name: {} for name in models}}).encode()
        self.assertFalse(parse_start(reply("claude-haiku-5-5"), 0, NOW).other_model)
        self.assertTrue(parse_start(reply("claude-haiku-5-5", "claude-opus-5-5"), 0, NOW).other_model)

    def test_paid_credits_are_on_off_or_unknown(self):
        for value, expected in ((True, True), (False, False), (None, None), ("yes", None)):
            self.assertIs(expected, parse_usage(report(limit("session", 0), extra=value), NOW)[1])

    def test_false_only_means_credits_cant_pay_right_now(self):
        # Shapes from a real account with credits switched on, a monthly cap and
        # nothing left, and from one with no credits block at all.
        empty = {"is_enabled": False, "monthly_limit": 4000, "used_credits": 0, "utilization": 0, "currency": "CAD"}
        for block, expected in ((empty, False), ({**empty, "is_enabled": True}, True), (None, None), ("x", None)):
            output = report(limit("session", 0)).replace(b'{"is_enabled": false}', json.dumps(block).encode())
            self.assertIs(expected, parse_usage(output, NOW)[1])

    def test_saved_numbers_are_not_read_as_fresh(self):
        for note in ("Showing last-known usage", "rate limited until 3:14am"):
            with self.subTest(note=note):
                lines = [json.loads(line) for line in report(limit("session", 20, iso(NOW + 900))).splitlines()]
                lines[1]["message"] = {"content": [{"type": "text", "text": f"Plan usage\n{note}"}]}
                with self.assertRaises(Blocked) as raised:
                    parse_usage("\n".join(map(json.dumps, lines)).encode(), NOW)
                self.assertEqual(("usage_unavailable", "stale"), (str(raised.exception), raised.exception.detail))


class CommandTests(unittest.TestCase):
    """The real process path, with Python standing in for Claude Code."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.log = Path(directory.name) / "calls.jsonl"
        self.account = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
                        "subscriptionType": "pro", "email": "sample@example.invalid", "orgId": "sample"}
        self.version = "2.1.348 (Claude Code)"
        self.usage = report(limit("session", 36, iso(NOW + 9_000)), limit("weekly_all", 29, iso(NOW + 90_000)))
        real = claude_cli.subprocess.Popen

        def popen(command, **options):
            args = command[1:]
            with self.log.open("a", encoding="utf-8") as log:
                log.write(json.dumps({"args": args, "env": sorted(options["env"]), "cwd": options["cwd"]}) + "\n")
            text = (self.version.encode() if args == ["--version"] else
                    json.dumps(self.account).encode() if args[:2] == ["auth", "status"] else self.usage)
            path = Path(directory.name) / f"out-{len(self.calls())}"
            path.write_bytes(text)
            return real([sys.executable, "-I", "-c",
                         "import sys; sys.stdout.buffer.write(open(sys.argv[1], 'rb').read())", str(path)], **options)
        for target in (patch.object(claude_cli.subprocess, "Popen", popen),
                       patch.object(claude_cli, "claude_executables", lambda: iter([Path("claude")]))):
            target.start()
            self.addCleanup(target.stop)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []

    def test_a_read_is_only_the_usage_report(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "never", "ANTHROPIC_BASE_URL": "never",
                                     "CLAUDE_CODE_OAUTH_TOKEN": "never"}):
            reading = ClaudeCli().read()
        self.assertEqual((64.0, 71.0, "pro"), (reading.window("5h").remaining, reading.window("weekly").remaining, reading.plan))
        calls = self.calls()
        self.assertEqual([["--version"], ["auth", "status", "--json"]], [c["args"] for c in calls[:2]])
        self.assertEqual(["-p", "/usage"], calls[2]["args"][:2])
        self.assertIn("--no-session-persistence", calls[2]["args"])
        self.assertEqual("", calls[2]["args"][calls[2]["args"].index("--tools") + 1])
        for call in calls:
            self.assertFalse([key for key in call["env"] if "ANTHROPIC" in key or "TOKEN" in key])
            self.assertFalse(Path(call["cwd"]).exists())
        self.assertNotIn("sample", reading.account_tag)

    def test_only_a_claude_plan_counts(self):
        for change, reason in (({"loggedIn": False}, "sign_in_required"), ({"authMethod": "api_key"}, "api_account"),
                               ({"apiProvider": "bedrock"}, "api_account"), ({"loggedIn": "yes"}, "sign_in_unconfirmed")):
            with self.subTest(reason=reason), patch.dict(self.account, change), self.assertRaisesRegex(Blocked, reason):
                ClaudeCli().read()
        self.assertFalse([c for c in self.calls() if c["args"][0] == "-p"])

    def test_a_schedule_stays_with_its_account(self):
        tag = ClaudeCli().read().account_tag
        with patch.dict(self.account, {"email": "other@example.invalid"}), self.assertRaisesRegex(Blocked, "account_changed"):
            ClaudeCli(account_tag=tag).read()

    def test_old_builds_are_named_and_new_ones_are_not_pinned(self):
        self.version = "2.0.9 (Claude Code)"
        with self.assertRaises(Blocked) as error:
            ClaudeCli().read()
        self.assertEqual(("runtime_outdated", "2.0.9"), (str(error.exception), error.exception.version))
        self.version = "9.4.0 (Claude Code)"
        self.assertEqual(64.0, ClaudeCli().read().window("5h").remaining)

    def test_a_start_is_one_small_message_with_nothing_attached(self):
        from sentinel import claude_cli as module
        secrets = {"ANTHROPIC_API_KEY": "x", "ANTHROPIC_AUTH_TOKEN": "x", "ANTHROPIC_BASE_URL": "x",
                   "ANTHROPIC_DEFAULT_HAIKU_MODEL": "x", "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_OAUTH_TOKEN": "x"}
        order = []
        with patch.object(module, "signed_by", return_value=True), patch.dict(os.environ, secrets):
            ClaudeCli().start(lambda: order.append(len(self.calls())))
        calls = [c for c in self.calls() if c["args"][0] == "-p"]
        self.assertEqual(1, len(calls))
        # The attempt was written down before the program ran.
        self.assertEqual([len(self.calls()) - 1], order)
        args, env = calls[0]["args"], calls[0]["env"]
        for flag, value in (("--model", "haiku"), ("--fallback-model", "haiku"), ("--max-turns", "1"), ("--tools", ""),
                            ("--max-budget-usd", "0.01")):
            self.assertEqual(value, args[args.index(flag) + 1])
        for flag in ("--safe-mode", "--strict-mcp-config", "--no-session-persistence"):
            self.assertIn(flag, args)
        self.assertIn("CLAUDE_CODE_MAX_RETRIES", env)
        self.assertFalse(set(secrets) & set(env))
        self.assertIn("UsageLoop-", calls[0]["cwd"])

    def test_a_program_windows_will_not_run_is_told_apart_from_a_lost_message(self):
        from sentinel import claude_cli as module
        with patch.object(module, "signed_by", return_value=True):
            cli = ClaudeCli()
            cli.prepare()
            with patch.object(module.subprocess, "Popen", side_effect=PermissionError("blocked")), \
                    self.assertRaises(module.NotStarted):
                cli.start(lambda: None)

    def test_an_unsigned_program_never_gets_a_message(self):
        with patch.object(claude_cli, "signed_by", return_value=False), self.assertRaisesRegex(Blocked, "runtime_untrusted"):
            ClaudeCli().start(lambda: self.fail("A request was about to be sent."))
        self.assertFalse([c for c in self.calls() if c["args"][0] == "-p"])


class FakeClaude:
    """Opens a window the way Claude does: at the first message, rounded down to ten minutes."""

    def __init__(self, now=NOW):
        self.now, self.account_tag, self.sends = now, "a" * 64, 0
        self.reset, self.used, self.weekly, self.five = None, 0.0, 40.0, True
        self.trusted, self.reply, self.paid, self.fail_reads = True, True, False, 0
        self.last_reading, self.version = None, "2.1.348"

    def sleep(self, seconds):
        self.now += seconds

    def check_publisher(self):
        if not self.trusted:
            raise Blocked("runtime_untrusted")

    def read(self):
        if self.fail_reads:
            self.fail_reads -= 1
            raise Blocked("usage_unavailable")
        if self.reset is not None and self.reset <= self.now:
            self.reset, self.used = None, 0.0
        buckets = (Bucket("weekly", 100 - self.weekly, self.now + 200_000, "Claude"),)
        if self.five:
            buckets = (Bucket("5h", 100 - self.used, self.reset, "Claude"), *buckets)
        self.last_reading = ClaudeReading(buckets, self.now, "pro", self.account_tag, False)
        return self.last_reading

    def start(self, on_request_starting):
        self.check_publisher()
        on_request_starting()
        self.sends += 1
        submitted = self.now
        if self.reply is not None:
            self.reset, self.used = float(int(self.now) // 600 * 600 + FIVE), 1.0
        self.now += 3
        return StartResult(bool(self.reply), submitted, self.reset, self.paid)


class StartTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cli = FakeClaude()
        self.history = ClaudeHistory(self.root / "claude.jsonl")

    def run_mode(self, mode, **options):
        runner = ClaudeOperationRunner(self.cli, ClaudeHistory(self.history.path), clock=lambda: self.cli.now,
                                       sleep=self.cli.sleep, cancelled=options.pop("cancelled", lambda: False))
        return runner.run(mode, **options)

    def test_a_start_is_confirmed_by_a_fresh_read_and_happens_once(self):
        outcome = self.run_mode("bootstrap")
        self.assertEqual(("verified", True, self.cli.reset), (outcome.status, outcome.sent, outcome.reset_at))
        self.assertEqual("already_anchored", self.run_mode("sync").status)
        self.assertEqual("cooldown", self.run_mode("bootstrap").status)
        self.assertEqual(1, self.cli.sends)
        self.assertEqual([("manual", "verified")], [row[1:] for row in self.history.recent_events()])

    def test_a_window_that_is_already_running_is_left_alone(self):
        self.cli.reset, self.cli.used = NOW + 5_000, 12.0
        outcome = self.run_mode("bootstrap")
        self.assertEqual(("already_anchored", False, int(NOW + 5_000)), (outcome.status, outcome.sent, outcome.reset_at))
        self.assertEqual(0, self.cli.sends)
        self.assertEqual("observed", self.history.recent_events()[0][1])

    def test_continues_after_each_reset_exactly_once(self):
        self.run_mode("bootstrap")
        for expected in (2, 3):
            boundary = int(self.cli.reset)
            self.cli.now = boundary + 5
            self.assertEqual("reset_buffer", self.run_mode("rollover", boundary=boundary).status)
            self.cli.now = boundary + 60
            self.assertEqual("verified", self.run_mode("rollover", boundary=boundary, due=lambda: True).status)
            self.assertNotEqual("verified", self.run_mode("rollover", boundary=boundary, due=lambda: True).status)
            self.assertEqual(expected, self.cli.sends)

    def test_an_unclear_send_blocks_everything_for_five_hours(self):
        self.cli.reply = None
        self.assertEqual("needs_review", self.run_mode("bootstrap").status)
        self.cli.now = NOW + FIVE - 60
        for _ in range(3):
            self.assertEqual("needs_review", self.run_mode("bootstrap").status)
        self.assertEqual(1, self.cli.sends)
        self.cli.reply, self.cli.now = True, NOW + FIVE + 10
        self.assertEqual("verified", self.run_mode("bootstrap").status)
        self.assertEqual(2, self.cli.sends)

    def test_failed_confirmation_reads_do_not_send_again(self):
        original = self.cli.start

        def start(callback):
            result = original(callback)
            self.cli.fail_reads = 9
            return StartResult(result.ok, result.submitted_at)  # A reply that names no window.
        self.cli.start = start
        self.assertEqual("needs_review", self.run_mode("bootstrap").status)
        self.cli.fail_reads = 0
        # A later read finds the window, without rewriting what the start proved.
        outcome = self.run_mode("sync")
        self.assertEqual(("already_anchored", int(self.cli.reset)), (outcome.status, outcome.reset_at))
        self.assertEqual("failed_guarded", self.history.trigger_attempts()[0].state)
        self.assertEqual(1, self.cli.sends)

    def test_reasons_not_to_send(self):
        for change, status in (({"weekly": 100.0}, "weekly_exhausted"), ({"five": False}, "weekly_only"),
                               ({"used": 4.0}, "not_eligible"), ({"trusted": False}, "runtime_untrusted"),
                               ({"fail_reads": 1}, "usage_unavailable")):
            with self.subTest(status=status):
                self.cli.__dict__.update(FakeClaude().__dict__ | change)
                outcome = self.run_mode("bootstrap")
                self.assertEqual((status, False), (outcome.status, outcome.sent))
        self.assertEqual(0, self.cli.sends)
        self.assertEqual([], self.history.trigger_attempts())

    def test_cancelling_or_missing_the_moment_sends_nothing(self):
        self.assertEqual("cancelled", self.run_mode("bootstrap", cancelled=lambda: True).status)
        self.assertEqual("stale_preflight", self.run_mode("bootstrap", due=lambda: False).status)
        self.assertEqual("failed_recoverable", self.history.trigger_attempts()[0].state)
        self.assertEqual(0, self.cli.sends)
        self.assertEqual("verified", self.run_mode("bootstrap").status)

    def test_paid_usage_is_reported(self):
        self.cli.paid = True
        self.assertEqual("extra_usage", self.run_mode("bootstrap").status)

    def test_accounts_never_share_a_clock(self):
        self.run_mode("bootstrap")
        self.history.account_tag = "b" * 64
        self.assertIsNone(self.history.latest_reset())
        self.assertEqual([], self.history.recent_events())

    def test_a_window_claude_ended_early_stops_counting(self):
        self.run_mode("bootstrap")
        self.cli.reset, self.cli.used = None, 0.0
        # Right after a start an empty report only means it hasn't caught up.
        self.assertEqual("already_anchored", self.run_mode("sync").status)
        self.cli.now += 660
        self.assertEqual("unanchored", self.run_mode("sync").status)
        self.assertIsNone(self.history.latest_reset())


@unittest.skipUnless(os.name == "nt", "Windows desktop scheduler")
class ControlTests(unittest.TestCase):
    def setUp(self):
        from PySide6.QtWidgets import QApplication, QWidget
        from sentinel.app_controller import ApplicationController
        from sentinel.app_state import AppSettings, AppStateStore
        from sentinel.claude_controls import ClaudeControls
        from sentinel.claude_usage import ClaudeReader
        self.app = QApplication.instance() or QApplication([])
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        window = QWidget()
        self.addCleanup(window.close)
        self.store = AppStateStore(Path(directory.name) / "state.json")
        self.controller = window.controller = ApplicationController([], self.store)
        self.controller.start()
        self.controller.settings = AppSettings(claude_enabled=True)
        self.cli = FakeClaude()
        self.reader = ClaudeReader(True)
        offered = patch.object(ClaudeControls, "offered", True)
        offered.start()
        self.addCleanup(offered.stop)
        self.controls = ClaudeControls(window, self.reader)
        real = ClaudeOperationRunner
        for target in (
            patch("sentinel.schedule_controls.time.time", lambda: self.cli.now),
            patch("sentinel.claude_controls.ClaudeCli", return_value=self.cli),
            patch("sentinel.claude_controls.installed_builds", return_value="build"),
            patch("sentinel.claude_controls.ClaudeOperationRunner", side_effect=lambda cli, history, **options: real(
                cli, history, clock=lambda: cli.now, sleep=cli.sleep, cancelled=options["cancelled"])),
        ):
            target.start()
            self.addCleanup(target.stop)

    def finish(self):
        from PySide6.QtCore import QThreadPool
        for _ in range(3):
            self.assertTrue(QThreadPool.globalInstance().waitForDone(5_000))
            self.app.processEvents()

    def test_nothing_is_sent_until_a_schedule_is_saved(self):
        for _ in range(3):
            self.controls.evaluate()
            self.finish()
        self.assertEqual(0, self.cli.sends)
        self.assertFalse(self.store.load().claude_schedule.enabled)
        self.assertEqual("off", self.controls.view(self.cli.now).state)

    def test_saving_reads_first_then_the_schedule_continues_by_itself(self):
        local = datetime.fromtimestamp(self.cli.now)
        self.controls.run("authorize", pending=AgySchedule(True, "daily", daily=(local.hour, local.minute)))
        self.finish()
        saved = self.store.load().claude_schedule
        self.assertTrue(saved.enabled)
        self.assertEqual(self.cli.account_tag, saved.account_tag)
        self.assertFalse(self.store.load().automation_enabled)
        self.controls.evaluate()
        self.finish()
        self.assertEqual(1, self.cli.sends)
        self.assertEqual("on", self.controls.view(self.cli.now).state)
        self.controller.set_claude_schedule(AgySchedule(True, CONTINUOUS, account_tag=saved.account_tag))
        self.controls.changed()
        for expected in (2, 3):
            self.cli.now = self.cli.reset + 61
            self.controls.evaluate()
            self.finish()
            self.controls.evaluate()
            self.finish()
            self.assertEqual(expected, self.cli.sends)
        self.controls.toggle_pause()
        self.cli.now = self.cli.reset + 61
        self.controls.evaluate()
        self.finish()
        self.assertEqual(3, self.cli.sends)
        self.assertEqual("paused", self.controls.view(self.cli.now).state)

    def test_paid_usage_turns_the_schedule_off(self):
        self.controller.set_claude_schedule(AgySchedule(True, CONTINUOUS, account_tag=self.cli.account_tag))
        self.cli.paid = True
        self.controls.changed()
        self.controls.run("bootstrap")
        self.finish()
        self.assertFalse(self.store.load().claude_schedule.enabled)
        view = self.controls.view(self.cli.now)
        self.assertEqual("attention", view.state)
        self.assertIn("extra usage", view.text)

    def test_the_schedule_learns_from_ordinary_checks(self):
        self.controller.set_claude_schedule(AgySchedule(True, CONTINUOUS, account_tag=self.cli.account_tag))
        self.controls.changed()
        self.cli.reset, self.cli.used = NOW + 5_000, 20.0
        self.reader.deliver(self.cli.read())
        self.assertEqual(int(NOW + 5_000), self.controls.reset)
        other = ClaudeReading(self.cli.read().buckets, self.cli.now, "pro", "c" * 64, False)
        self.cli.reset = NOW + 9_000
        self.controls.observe(other)
        self.assertEqual(int(NOW + 5_000), self.controls.reset)


class ReaderTests(unittest.TestCase):
    def setUp(self):
        from PySide6.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])

    def test_a_build_that_stops_reporting_is_not_asked_again_by_itself(self):
        from sentinel.claude_usage import ClaudeReader
        builds = ["one"]
        with patch("sentinel.claude_usage.installed_builds", side_effect=lambda: builds[0]):
            reader = ClaudeReader(True, True)
            with patch.object(reader, "_begin") as begin:
                reader.tick(NOW)
                begin.assert_called_once()
                stop = reader.stop = object.__new__(type("Stop", (), {"set": lambda self: None}))
                reader._finished(stop, Blocked("usage_unrecognized"), "2.9.0")
                self.assertEqual("blocked", reader.problem.kind)
                reader.next_read = 0
                reader.tick(NOW)
                begin.assert_called_once()
                builds[0] = "two"
                reader.next_read = 0
                reader.tick(NOW)
                self.assertEqual(2, begin.call_count)

    def test_signing_out_clears_numbers_but_a_hiccup_keeps_them(self):
        from sentinel.claude_usage import ClaudeReader
        reader = ClaudeReader(True)
        reading = ClaudeReading((Bucket("5h", 64, NOW + 900, "Claude"),), NOW, "max", "a" * 64, False)
        for status, kept in (("usage_unavailable", True), ("sign_in_required", False)):
            reader.deliver(reading)
            stop = reader.stop = object.__new__(type("Stop", (), {"set": lambda self: None}))
            reader._finished(stop, Blocked(status), "")
            self.assertEqual(kept, bool(reader.buckets))
            self.assertTrue(reader.view(NOW + 60).note if kept else reader.view(NOW + 60).empty_title)


if __name__ == "__main__":
    unittest.main()

"""PR #14's fixed vs sliding resets, stream safety and provider isolation."""
from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sentinel.agy import Bucket
from sentinel.agy_runtime import AgyHistory, AgyOperationRunner, AgyBlocked, group_to_snapshot
from sentinel.agy_schedule import AgySchedule
from sentinel.agy_trigger import AGY_MODEL, AgyHeadlessRunner, session_options, parse_stream_events
from sentinel.app_state import AppStateStore
from sentinel.app_controller import ApplicationController
from sentinel.classifier import classify
from sentinel.schedule import DAILY, CONTINUOUS, WEEKLY
from sentinel.single_instance import SingleInstanceGuard
from sentinel.trigger import TriggerRunResult


class SimulatedCLI:
    def __init__(self):
        self.account_tag = "a"*64
        self.now = 1800000000
        self.reset = None
        self.week = 94
        self.calls = self.sends = 0
        self.result = "headless_success"
        self.before = lambda: None

    def preflight(self):
        pass

    def read_usage(self):
        self.calls += 1
        active = self.reset is not None and self.reset > self.now
        return (Bucket("5h", 99.94 if active else 100, self.reset if active else self.now + 17996),
                Bucket("weekly", self.week, 1800600000), Bucket("5h", 0, self.now + 45, "Claude / GPT"))

    def run(self, *, on_request_starting):
        self.before()
        on_request_starting()
        self.sends += 1
        self.reset = self.now + 17998
        return TriggerRunResult(self.result, True, self.now)

    def sleep(self, seconds):
        self.now += seconds


class SchedulingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        # Exercise a real OS lock without taking the installed scheduler's
        # mutex or racing a parallel acceptance run.
        self.enterContext(patch("sentinel.agy_runtime.SingleInstanceGuard",
                                lambda name: SingleInstanceGuard(name + "-" + self.root.name, lock_root=self.root)))
        self.history = AgyHistory(self.root / "agy-gemini.jsonl")
        self.cli = SimulatedCLI()

    def runner(self, **kwargs):
        return AgyOperationRunner(self.cli, AgyHistory(self.history.path), clock=lambda: self.cli.now,
                                  sleep=self.cli.sleep, **kwargs)

    def test_real_history_restart_verified_then_rollover_and_no_duplicate(self):
        outcome = self.runner().run("bootstrap")
        self.assertEqual("verified", outcome.status)
        self.assertEqual(self.history.latest_reset(), self.cli.reset)
        self.assertEqual("cooldown", self.runner().run("bootstrap").status)
        boundary = self.cli.reset
        self.cli.now = boundary + 60
        self.assertEqual("unknown_boundary", self.runner().run("rollover", boundary=boundary+1).status)
        self.assertEqual("verified", self.runner().run("rollover", boundary=boundary).status)
        self.assertEqual("already_recorded", self.runner().run("rollover", boundary=boundary).status)
        self.assertEqual(2, self.cli.sends)
        self.assertEqual(["bootstrap", "rollover"], [a.mode for a in self.history.trigger_attempts()])
        self.assertFalse((self.root / "sentinel.jsonl").exists())

    def test_unclear_send_needs_explicit_review_and_new_boundary(self):
        self.cli.result = "headless_timeout"
        self.assertEqual("needs_review", self.runner().run("bootstrap").status)
        boundary = self.cli.reset
        self.assertEqual("already_anchored", self.runner().run("sync").status)
        self.assertEqual("needs_review", self.runner().run("bootstrap").status)
        self.assertEqual("already_anchored", self.runner().run("review").status)
        self.assertEqual("needs_review", self.runner().run("bootstrap").status)
        self.cli.now = boundary + 60
        self.cli.result = "headless_success"
        self.assertEqual("verified", self.runner().run("rollover", boundary=boundary).status)
        self.assertEqual("failed_guarded", self.history.trigger_attempts()[0].state)
        self.assertEqual(2, self.cli.sends)

    def test_killed_process_and_broken_history_fail_closed(self):
        self.history.path.write_text("broken\n")
        self.assertFalse(self.runner().run("bootstrap").sent)
        self.history.path.write_text("")
        attempt = self.history.reserve_trigger(mode="bootstrap", idempotency_key="agy:gemini:bootstrap",
                    boundary_reset_at=None, model=AGY_MODEL, reasoning_effort="medium", now=self.cli.now)
        self.history.transition_trigger(attempt.attempt_id, "launch_attempted", now=self.cli.now)
        self.cli.sleep(36000)
        self.assertEqual("needs_review", self.runner().run("bootstrap").status)
        self.assertEqual("unanchored", self.runner().run("review").status)
        self.assertEqual("needs_review", self.runner().run("bootstrap").status)
        self.assertEqual(0, self.cli.sends)

    def test_cancellation_and_lost_due_slot_at_launch(self):
        self.assertFalse(self.runner(cancelled=lambda: self.cli.calls >= 2).run("bootstrap").sent)
        self.assertFalse(self.runner().run("bootstrap", due=lambda: False).sent)
        self.cli.before = lambda: self.cli.sleep(21)
        self.assertFalse(self.runner().run("bootstrap").sent)
        self.assertEqual(0, self.cli.sends)
        self.assertEqual(["failed_recoverable"] * 2, [a.state for a in self.history.trigger_attempts()])

    def test_simultaneous_manual_and_timer_share_one_guard(self):
        second = []
        self.cli.before = lambda: second.append(self.runner().run("bootstrap").status)
        self.assertTrue(self.runner().run("bootstrap").sent)
        self.assertEqual(["busy"], second)
        self.assertEqual(1, self.cli.sends)

    def test_weekly_block_and_active_user_session_never_send(self):
        self.cli.week = 0
        self.assertEqual("weekly_exhausted", self.runner().run("bootstrap").status)
        self.cli.week = 90
        self.cli.reset = self.cli.now + 15000
        self.assertEqual("already_anchored", self.runner().run("bootstrap").status)
        self.assertEqual(0, self.cli.sends)

    def test_success_without_fixed_reset_is_not_verified(self):
        source = self.cli.read_usage
        def sliding():
            self.cli.reset = None
            return source()
        self.cli.read_usage = sliding
        self.assertEqual("needs_review", self.runner().run("bootstrap").status)
        self.assertEqual("needs_review", self.runner().run("bootstrap").status)
        self.assertEqual(1, self.cli.sends)

    def test_duplicate_stale_or_missing_bucket_and_other_group_rejected(self):
        first, week, other = self.cli.read_usage()
        for bad in ((first,), (other, week), (first, first, week),
                    (Bucket("5h", 100, None), week), (first, Bucket("weekly", 80, self.cli.now))):
            with self.assertRaises(AgyBlocked):
                group_to_snapshot(bad, self.cli.now)
        self.assertEqual("ABSENT", classify([group_to_snapshot((first, week), self.cli.now)]).state)

    def test_daily_weekly_continuous_and_sleep(self):
        utc = timezone.utc
        monday = datetime(2026, 12, 14, 4, tzinfo=utc).timestamp()
        daily = AgySchedule(True, DAILY)
        self.assertEqual("bootstrap", daily.opportunity(monday, None, timezone=utc).mode)
        self.assertTrue(daily.opportunity(monday, None, timezone=utc).due(monday))
        self.assertFalse(daily.opportunity(monday+601, None, timezone=utc).due(monday+601))
        reset = int(monday + 18000)
        self.assertEqual(monday+86400, daily.opportunity(monday, reset, timezone=utc).target)
        weekly = AgySchedule(True, WEEKLY, weekly=((4, 0), (6, 0)) + ((4, 0),)*5)
        self.assertEqual(reset+60, weekly.opportunity(monday, reset, timezone=utc).target)
        late = int(monday + 22*3600)
        self.assertEqual(monday+26*3600, weekly.opportunity(late, late, timezone=utc).target)
        continuous = AgySchedule(True, CONTINUOUS)
        self.assertEqual("sync", continuous.opportunity(monday, None).mode)
        self.assertEqual("sync", continuous.opportunity(reset+20000, reset).mode)
        self.assertFalse(AgySchedule().opportunity(monday, reset).due(monday))

    def test_persist_off_by_default_and_opt_out_retains_times_not_authorization(self):
        store = AppStateStore(self.root / "state.json")
        controller = ApplicationController([], store)
        controller.start()
        plan = AgySchedule(True, WEEKLY, (7, 10), ((8, 20),)*7, "a"*64)
        self.assertFalse(controller.set_agy_schedule(plan))
        original = controller.settings
        self.assertTrue(controller.set_antigravity(True))
        self.assertFalse(store.load().agy_schedule.enabled)
        self.assertTrue(controller.set_agy_schedule(plan))
        self.assertEqual(plan, store.load().agy_schedule)
        controller.set_antigravity(False)
        controller.set_antigravity(True)
        self.assertEqual(plan.paused(), store.load().agy_schedule)
        self.assertEqual(original.schedule_mode, store.load().schedule_mode)
        for values in ({"daily": [True, 0]}, {"weekly": []}, {"account_tag": ""}, {"enabled": "on"}):
            self.assertFalse(AgySchedule.load(asdict(plan) | values, integrated=True).enabled)

    def test_fixed_model_stream_no_tools_and_no_credit_fallback(self):
        settings = json.loads(session_options()[1])
        self.assertIs(False, settings["useG1Credits"])
        self.assertEqual("strict", settings["toolPermission"])
        self.assertEqual({"command(*)", "unsandboxed(*)", "read_file(*)", "write_file(*)",
                          "read_url(*)", "execute_url(*)", "mcp(*)"}, set(settings["permissions"]["deny"]))
        def stream(step="user_input", turns=1, model=AGY_MODEL):
            values = [("init", {"model": model}), ("step_update", {"step_type": step}),
                      ("result", {"status": "SUCCESS", "num_turns": turns, "usage": {"input": 1}})]
            return b"\n".join(json.dumps({"event": kind, kind: obj}).encode() for kind, obj in values)
        self.assertEqual("headless_success", parse_stream_events(stream(), 0))
        for raw in (stream("tool"), stream(turns=2), stream(model="different"), stream()+b"\n{}", b""):
            self.assertNotEqual("headless_success", parse_stream_events(raw, 0))

    @unittest.skipUnless(os.name == "nt", "Windows profile")
    def test_auth_change_hooks_and_plugins_block(self):
        profile = self.root / "AntigravityProfile"
        cli = AgyHeadlessRunner(profile)
        hooks = profile / ".gemini/config/hooks.json"
        hooks.parent.mkdir(parents=True)
        hooks.write_text("{}")
        with self.assertRaisesRegex(AgyBlocked, "profile_unsafe"):
            cli._check_files()
        with patch.object(cli, "_check_binary"), patch.object(cli, "_read") as read:
            auth = b"Signed in as first@example.invalid (Google OAuth)."
            read.side_effect = [auth, b"[{}]"]
            with self.assertRaisesRegex(AgyBlocked, "profile_unsafe"):
                cli.check_isolation()
            read.side_effect = [auth.replace(b"first", b"second")]
            with self.assertRaisesRegex(AgyBlocked, "account_changed"):
                cli.check_isolation()

    def test_history_ignores_partial_batches_and_other_sign_ins(self):
        self.cli.reset = self.cli.now + 14000
        self.assertEqual("already_anchored", self.runner().run("sync").status)
        self.history.account_tag = "b"*64
        self.assertIsNone(self.history.latest_reset())
        self.history.account_tag = self.cli.account_tag
        self.assertEqual(self.cli.reset, self.history.latest_reset())
        lines = self.history.path.read_text().splitlines()
        self.history.path.write_text("\n".join(lines[1:]))
        self.assertIsNone(self.history.latest_reset())

    def test_provider_renews_full_period_without_a_turn_then_survives_restart(self):
        # Four identical full readings one period after a known deadline,
        # as observed with a live Pro subscription. No model turn is due.
        first = self.cli.now + 1200
        self.cli.reset = first
        self.assertEqual("already_anchored", self.runner().run("sync").status)
        self.cli.now = first + 60
        next_reset = first + 18000
        original = self.cli.read_usage
        self.cli.read_usage = lambda: (Bucket("5h", 100, next_reset), Bucket("weekly", 99.985, 1800600000))
        result = self.runner().run("rollover", boundary=first)
        self.assertEqual(("provider_continued", next_reset, False), (result.status, result.reset_at, result.sent))
        self.assertEqual(next_reset, self.history.latest_reset())
        self.assertEqual("already_anchored", self.runner().run("bootstrap").status)
        self.assertFalse(self.history.trigger_attempts())
        self.assertEqual(0, self.cli.sends)
        self.history.account_tag = "b"*64
        self.assertIsNone(self.history.latest_reset())
        self.cli.now = next_reset + 60
        self.cli.read_usage = original
        self.assertEqual("verified", self.runner().run("rollover", boundary=next_reset).status)
        self.assertEqual(1, self.cli.sends)

    def test_full_clock_must_match_previous_and_not_clear_ambiguous_turn(self):
        self.cli.result = "headless_timeout"
        self.assertEqual("needs_review", self.runner().run("bootstrap").status)
        prior = self.cli.reset
        self.runner().run("sync")
        self.cli.now = prior + 60
        candidate = prior + 18045
        self.cli.read_usage = lambda: (Bucket("5h", 100, candidate), Bucket("weekly", 95, 1800600000))
        self.assertEqual("not_eligible", self.runner().run("review").status)
        self.assertEqual(prior, self.history.latest_reset())
        candidate = prior + 18000
        self.assertEqual("provider_continued", self.runner().run("review").status)
        self.assertFalse(self.history.reviewed(self.history.trigger_attempts()[0], candidate))
        self.assertEqual("needs_review", self.runner().run("bootstrap").status)
        self.assertEqual(1, self.cli.sends)

    def test_full_static_cache_cannot_confirm_or_release(self):
        self.cli.read_usage = lambda: (Bucket("5h", 100, 1800017990), Bucket("weekly", 100, 1800600000))
        self.assertEqual("not_eligible", self.runner().run("review").status)
        self.assertIsNone(self.history.latest_reset())
        self.assertFalse(self.runner().run("bootstrap").sent)

    def test_cancellation_after_launch_keeps_guard(self):
        result = self.runner(cancelled=lambda: self.cli.sends > 0).run("bootstrap")
        self.assertTrue(result.sent)
        self.assertEqual("needs_review", result.status)
        self.assertEqual("needs_review", self.runner().run("bootstrap").status)
        self.assertEqual(1, self.cli.sends)

    @unittest.skipUnless(os.name == "nt", "Windows desktop scheduler")
    def test_desktop_dispatch_first_start_rollover_and_opt_out(self):
        from PySide6.QtWidgets import QApplication, QWidget
        from PySide6.QtCore import QThreadPool
        from sentinel.agy_card import AntigravityCard
        from sentinel.agy_controls import AgyControls
        from sentinel.app_state import AppSettings
        from unittest.mock import Mock
        app = QApplication.instance() or QApplication([])
        window = QWidget()
        self.addCleanup(window.close)
        store = AppStateStore(self.root / "state.json")
        ctl = window.controller = ApplicationController([], store)
        ctl.start()
        ctl.settings = AppSettings(antigravity_enabled=True)
        card = AntigravityCard(True)
        panel = AgyControls(window, card)
        local = datetime.fromtimestamp(self.cli.now)
        plan = AgySchedule(True, WEEKLY, weekly=((local.hour, local.minute),)*7)
        pool = QThreadPool.globalInstance()
        def finish():
            self.assertTrue(pool.waitForDone(3000))
            app.processEvents()
        def simulated(cli, history, **kwargs):
            return AgyOperationRunner(cli, history, clock=lambda: cli.now, sleep=cli.sleep,
                                      cancelled=kwargs["cancelled"])
        with patch("sentinel.agy_controls.time", Mock(time=lambda: self.cli.now)), \
                patch("sentinel.agy_controls.AgyHeadlessRunner", return_value=self.cli) as adapter, \
                patch("sentinel.agy_controls.AgyOperationRunner", side_effect=simulated):
            panel.evaluate()
            adapter.assert_not_called()
            panel.run("authorize", pending=plan)
            finish()
            finish()
            self.assertTrue(store.load().agy_schedule.enabled)
            self.assertFalse(store.load().automation_enabled)
            self.assertEqual(self.cli.sends, 1)
            self.assertEqual(panel.reset, self.cli.reset)
            self.cli.now = self.cli.reset + 60
            panel.evaluate()
            panel.evaluate()
            finish()
            self.assertEqual(self.cli.sends, 2)
            ctl.set_antigravity(False)
            panel.changed()
            adapter.reset_mock()
            self.cli.now = self.cli.reset + 60
            panel.evaluate()
            panel.run("bootstrap")
            adapter.assert_not_called()
            self.assertFalse(store.load().agy_schedule.enabled)

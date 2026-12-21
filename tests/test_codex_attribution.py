"""Which Codex windows UsageLoop may call its own, across clock and timing cases.

Each case models two clocks. The provider stamps resets in its own whole
seconds. UsageLoop records reads and the submission with this PC's clock, which
can run ahead of or behind the provider's. Nothing here changes a real clock or
contacts Codex.
"""

import math
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from sentinel.activity import start_outcome
from sentinel.chain import ChainCoordinator, ChainPolicy, _running_window_reset
from sentinel.classifier import Classification, classify
from sentinel.history import SafeHistory, window_seen
from sentinel.i18n import format_datetime
from sentinel.trigger import TriggerRunResult

from test_chain import BOUNDARY, FakeTrigger, snapshot

WINDOW = 18_000
ANCHORED = Classification("ANCHORED", "high", "fixed", {"sample_count": 4})


def timeline(pc_ahead=0.0, *, start=BOUNDARY + 60.25, send_delay=4.5, latency=0.3,
             external_at=None, jump=0.0, ours_reached=True, used=1):
    """Pre-send reads, the local submission time, and post-send reads.

    `pc_ahead` is how far this PC's clock runs ahead of the provider's.
    `external_at` is provider time of another client's first request.
    `jump` moves this PC's clock between the last read and the submission.
    """
    reads = [start + step for step in (0, 10.4, 20.8, 31.2)]
    preflight = [snapshot(t, math.floor(t - pc_ahead + latency) + WINDOW) for t in reads]
    submitted = reads[-1] + send_delay + jump
    ours = submitted - jump - pc_ahead + latency if ours_reached else None
    starts = [at for at in (ours, external_at) if at is not None]
    if not starts:
        post_reset = None
    else:
        post_reset = math.floor(min(starts)) + WINDOW
    post = []
    for step in (15, 25.4, 35.8, 46.2):
        local = submitted + step
        reset = post_reset if post_reset is not None else math.floor(local - pc_ahead + latency) + WINDOW
        post.append(snapshot(local, reset, used=used if post_reset is not None else 0))
    return preflight, submitted, post


class CodexAttributionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.history = SafeHistory(Path(self.directory.name) / "sentinel.jsonl")
        self.history.record_observation(snapshot(BOUNDARY - 30, BOUNDARY, used=12), ANCHORED,
                                        "codex-cli test")

    def run_start(self, preflight, submitted, post, *, result=None):
        trigger = FakeTrigger(result, submitted_at=submitted)
        outcome = ChainCoordinator(trigger, self.history, ChainPolicy()).run(preflight, lambda: post)
        return outcome, trigger, self.history.trigger_attempts()[-1]

    def assert_seen_not_attributed(self, outcome, attempt, post):
        self.assertEqual("ANCHOR_NOT_VERIFIED", outcome.status)
        self.assertEqual("failed_guarded", attempt.state)
        self.assertTrue(window_seen(attempt))
        self.assertEqual(post[-1].windows[0].resets_at, attempt.window_reset_at)
        pill, tone, detail = start_outcome(attempt)
        self.assertEqual(("Seen", "info"), (pill, tone))
        self.assertIn("couldn’t confirm which request started it", detail)
        self.assertNotIn("Confirmed", pill)

    def test_matching_or_slow_pc_clocks_confirm_the_start(self):
        for pc_ahead in (0.0, -0.4, -3.5, -60.0):
            with self.subTest(pc_ahead=pc_ahead):
                self.setUp()
                outcome, trigger, attempt = self.run_start(*timeline(pc_ahead))
                self.assertEqual("ANCHOR_VERIFIED", outcome.status)
                self.assertEqual("verified", attempt.state)
                self.assertFalse(window_seen(attempt))
                self.assertEqual(("Confirmed", "success"), start_outcome(attempt)[:2])
                self.assertEqual(1, trigger.calls)

    def test_a_pc_clock_ahead_of_codex_shows_the_window_without_claiming_it(self):
        # The 3.5 second case matches readings from a real PC. The same evidence
        # fits a stale read plus another client's start, so it stays unattributed.
        for pc_ahead in (3.5, 60.0):
            with self.subTest(pc_ahead=pc_ahead):
                self.setUp()
                preflight, submitted, post = timeline(pc_ahead)
                outcome, trigger, attempt = self.run_start(preflight, submitted, post)
                self.assert_seen_not_attributed(outcome, attempt, post)
                self.assertEqual(1, trigger.calls)

    def test_subsecond_rounding_either_confirms_or_shows_the_window(self):
        # Whole-second resets make a fraction of a second decide the result.
        # Neither side of that line may claim more than the readings show.
        expected = {0.75: "ANCHOR_VERIFIED", 0.05: "ANCHOR_NOT_VERIFIED"}
        for fraction, status in expected.items():
            with self.subTest(fraction=fraction):
                self.setUp()
                # Reads start 35.7 seconds before the send, so the send lands at .fraction.
                preflight, submitted, post = timeline(0.4, start=BOUNDARY + 100 + fraction - 35.7)
                outcome, _, attempt = self.run_start(preflight, submitted, post)
                self.assertEqual(status, outcome.status)
                if status == "ANCHOR_NOT_VERIFIED":
                    self.assert_seen_not_attributed(outcome, attempt, post)

    def test_clock_changes_between_read_and_send_never_create_confirmation(self):
        # A sync that moves the PC clock forward makes the window look early.
        preflight, submitted, post = timeline(0.0, jump=2.0)
        outcome, _, attempt = self.run_start(preflight, submitted, post)
        self.assert_seen_not_attributed(outcome, attempt, post)
        # A clock set back past the last read cannot be ordered at all.
        self.setUp()
        preflight, submitted, post = timeline(0.0, jump=-40.0)
        outcome, _, attempt = self.run_start(preflight, submitted, post)
        self.assert_seen_not_attributed(outcome, attempt, post)

    def test_slow_thread_start_after_the_last_read_still_confirms(self):
        outcome, _, attempt = self.run_start(*timeline(0.0, send_delay=40.0))
        self.assertEqual("ANCHOR_VERIFIED", outcome.status)
        self.assertEqual("verified", attempt.state)

    def test_sleep_between_read_and_send(self):
        # Waking long after the read: Codex still opens the window at the send.
        outcome, _, _ = self.run_start(*timeline(0.0, send_delay=2 * 3600))
        self.assertEqual("ANCHOR_VERIFIED", outcome.status)
        # Another client used Codex while this PC slept. That window is shown, not claimed.
        self.setUp()
        preflight, submitted, post = timeline(0.0, send_delay=2 * 3600,
                                              external_at=BOUNDARY + 1800)
        outcome, _, attempt = self.run_start(preflight, submitted, post)
        self.assert_seen_not_attributed(outcome, attempt, post)

    def test_another_client_just_before_the_send_is_not_claimed(self):
        # Two seconds before this send, after the last read. Inside the same
        # provider second the two starts would carry the same reset.
        submitted = timeline(0.0)[1]
        preflight, submitted, post = timeline(0.0, external_at=submitted - 2.0)
        outcome, _, attempt = self.run_start(preflight, submitted, post)
        self.assert_seen_not_attributed(outcome, attempt, post)

    def test_another_client_just_after_a_lost_send_cannot_be_told_apart(self):
        # Known limit: when this request may not have reached Codex and another
        # client starts a window a second later, the readings match a normal
        # start exactly. Both get the same record, and neither sends again.
        lost = TriggerRunResult("turn_start_unconfirmed", True)
        delivered, submitted, delivered_post = timeline(0.0)
        other, _, other_post = timeline(0.0, ours_reached=False,
                                        external_at=submitted + 0.3 + 0.9)
        first = self.run_start(delivered, submitted, delivered_post)
        self.setUp()
        second = self.run_start(other, submitted, other_post, result=lost)
        self.assertEqual(first[0].status, second[0].status)
        self.assertEqual(first[2].state, second[2].state)
        self.assertEqual(1, first[1].calls)
        self.assertEqual(1, second[1].calls)

    def test_confirmed_start_can_report_zero_percent_used(self):
        outcome, _, attempt = self.run_start(*timeline(0.0, used=0))
        self.assertEqual("ANCHOR_VERIFIED", outcome.status)
        self.assertIsNotNone(attempt.window_reset_at)

    def test_lost_response_with_and_without_a_window(self):
        lost = TriggerRunResult("turn_stream_unavailable", True)
        preflight, submitted, post = timeline(3.5)
        outcome, trigger, attempt = self.run_start(preflight, submitted, post, result=lost)
        self.assert_seen_not_attributed(outcome, attempt, post)
        self.setUp()
        preflight, submitted, post = timeline(0.0, ours_reached=False)
        outcome, trigger, attempt = self.run_start(preflight, submitted, post, result=lost)
        self.assertEqual("ANCHOR_NOT_VERIFIED", outcome.status)
        self.assertFalse(window_seen(attempt))
        self.assertIsNone(attempt.window_reset_at)
        self.assertEqual(("Not confirmed", "warning"), start_outcome(attempt)[:2])
        self.assertEqual(1, trigger.calls)

    def test_a_different_bucket_after_the_send_is_not_shown_as_this_window(self):
        preflight, submitted, post = timeline(0.0)
        post = [replace(item, windows=(replace(item.windows[0], limit_id="other"), item.windows[1]))
                for item in post]
        outcome, _, attempt = self.run_start(preflight, submitted, post)
        self.assertEqual("ANCHOR_NOT_VERIFIED", outcome.status)
        self.assertIsNone(attempt.window_reset_at)
        self.assertFalse(window_seen(attempt))

    def test_reset_at_or_before_the_last_read_is_not_a_running_window(self):
        preflight, _, post = timeline(0.0)
        last = post[-1].observed_at
        for reset in (math.floor(last), math.floor(last) - 1):
            with self.subTest(reset=reset):
                ended = [replace(item, windows=(replace(item.windows[0], resets_at=reset),
                                                item.windows[1])) for item in post]
                self.assertIsNone(_running_window_reset(preflight, ended))

    def test_restart_during_verification_never_sends_again(self):
        attempt = self.history.reserve_trigger(
            mode="rollover", idempotency_key=f"rollover:{BOUNDARY}", boundary_reset_at=BOUNDARY,
            model="gpt-5.6-sol", reasoning_effort="low", now=BOUNDARY + 61)
        self.history.transition_trigger(attempt.attempt_id, "launch_attempted", now=BOUNDARY + 62)
        self.history.transition_trigger(attempt.attempt_id, "request_possibly_sent", now=BOUNDARY + 63)
        trigger = FakeTrigger()
        preflight, _, post = timeline(0.0, start=BOUNDARY + 120)
        result = ChainCoordinator(trigger, SafeHistory(self.history.path), ChainPolicy()).run(
            preflight, lambda: post)
        self.assertEqual("ATTEMPT_ALREADY_RECORDED", result.status)
        self.assertEqual(0, trigger.calls)
        saved = SafeHistory(self.history.path).trigger_attempts()[-1]
        self.assertEqual(("Not confirmed", "warning"), start_outcome(saved)[:2])

    def test_schedule_after_an_unattributed_window(self):
        preflight, submitted, post = timeline(3.5)
        outcome, trigger, attempt = self.run_start(preflight, submitted, post)
        self.assertEqual("ANCHOR_NOT_VERIFIED", outcome.status)
        for item in post:
            self.history.record_observation(item, classify(post), "codex-cli test")
        reset = attempt.window_reset_at
        coordinator = ChainCoordinator(trigger, self.history, ChainPolicy())

        # While the window runs, a fixed reading starts nothing.
        running = [snapshot(reset - 3600 + step, reset) for step in (0, 10, 20, 30)]
        self.assertEqual("ALREADY_ANCHORED", coordinator.run(running, lambda: post).status)
        # A sliding reading inside the window contradicts what was seen. Still nothing is sent.
        sliding = [snapshot(reset - 3600 + step, reset - 3600 + step + WINDOW) for step in (0, 10, 20, 30)]
        self.assertNotIn(coordinator.run(sliding, lambda: post).status,
                         {"ANCHOR_VERIFIED", "ANCHOR_NOT_VERIFIED"})
        self.assertEqual(1, trigger.calls)

        # After that window ends, the normal schedule starts the next one once.
        after, after_submitted, after_post = timeline(0.0, start=reset + 61.25)
        trigger.submitted_at = after_submitted
        result = coordinator.run(after, lambda: after_post)
        self.assertEqual("ANCHOR_VERIFIED", result.status)
        self.assertEqual(reset, result.boundary_reset_at)
        self.assertEqual(2, trigger.calls)

    def test_saved_reset_appears_with_the_seen_window(self):
        preflight, submitted, post = timeline(3.5)
        _, _, attempt = self.run_start(preflight, submitted, post)
        detail = start_outcome(attempt)[2]
        expected = format_datetime(datetime.fromtimestamp(attempt.window_reset_at), "%I:%M %p")
        self.assertIn("Resets at", detail)
        self.assertIn(expected, detail)

    def test_schedule_line_says_active_while_the_window_runs_then_seen(self):
        from sentinel.ui_components import automatic_start_history_copy
        preflight, submitted, post = timeline(3.5)
        _, _, attempt = self.run_start(preflight, submitted, post)
        reset = attempt.window_reset_at
        running = automatic_start_history_copy(self.history, now=reset - 600)
        self.assertIn("Window active · Resets at", running)
        ended = automatic_start_history_copy(self.history, now=reset + 600)
        self.assertTrue(ended.endswith("Window seen"), ended)
        for line in (running, ended):
            self.assertNotIn("Successful", line)
            self.assertNotIn("Not verified", line)

    def test_older_records_keep_their_saved_meaning(self):
        # Records from 1.8.1 and earlier carry no reset. They show what was
        # saved then and gain no reset or confirmation.
        attempt = self.history.reserve_trigger(
            mode="rollover", idempotency_key=f"rollover:{BOUNDARY}", boundary_reset_at=BOUNDARY,
            model="gpt-5.6-sol", reasoning_effort="low", now=BOUNDARY + 61)
        for state in ("launch_attempted", "request_possibly_sent"):
            self.history.transition_trigger(attempt.attempt_id, state, now=BOUNDARY + 62)
        self.history.transition_trigger(attempt.attempt_id, "failed_guarded",
                                        outcome="anchor_not_verified", observed_state="ANCHORED",
                                        now=BOUNDARY + 120)
        saved = SafeHistory(self.history.path).trigger_attempts()[-1]
        self.assertIsNone(saved.window_reset_at)
        pill, _, detail = start_outcome(saved)
        self.assertEqual("Seen", pill)
        self.assertNotIn("Resets at", detail)
        unclear = self.history.reserve_trigger(
            mode="bootstrap", idempotency_key="bootstrap:" + "a" * 32, boundary_reset_at=None,
            model="gpt-5.6-sol", reasoning_effort="low", now=BOUNDARY + 200)
        self.history.transition_trigger(unclear.attempt_id, "launch_attempted", now=BOUNDARY + 201)
        self.history.transition_trigger(unclear.attempt_id, "failed_guarded",
                                        outcome="verification_unavailable", observed_state="UNKNOWN",
                                        now=BOUNDARY + 202)
        saved = SafeHistory(self.history.path).trigger_attempts()[-1]
        self.assertEqual(("Not confirmed", "warning"), start_outcome(saved)[:2])


if __name__ == "__main__":
    unittest.main()

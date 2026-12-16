import json
import unittest
from pathlib import Path

from sentinel.quota import normalize_rate_limits, select_five_hour


FIXTURES = Path(__file__).parent / "fixtures"


class QuotaNormalizationTests(unittest.TestCase):
    def test_multi_bucket_response_preserves_windows_without_legacy_duplicates(self):
        payload = json.loads((FIXTURES / "rate_limits_read.json").read_text(encoding="utf-8"))
        snapshot = normalize_rate_limits(payload, observed_at=2000000000)

        self.assertEqual(3, len(snapshot.windows))
        self.assertEqual({30, 300, 10080}, {window.duration_minutes for window in snapshot.windows})
        self.assertNotIn("must-not-be-normalized-or-logged", repr(snapshot))
        self.assertNotIn("not persisted", repr(snapshot))

    def test_reset_credit_count_distinguishes_zero_from_missing_or_invalid(self):
        for resets, expected in (
            (None, None), ({"credits": [{"id": "ignored"}]}, None),
            ({"availableCount": True}, None), ({"availableCount": -1}, None),
            ({"availableCount": "2"}, None), ({"availableCount": 0}, 0),
            ({"availableCount": 2, "credits": []}, 2),
        ):
            with self.subTest(resets=resets):
                snapshot = normalize_rate_limits({"rateLimitResetCredits": resets}, 500)
                self.assertEqual(expected, snapshot.reset_credit_count)

    def test_five_hour_selection_uses_duration_not_primary_position(self):
        payload = {
            "rateLimits": {
                "limitId": "codex",
                "primary": {"usedPercent": 9, "windowDurationMins": 10080, "resetsAt": 2000604800},
                "secondary": {"usedPercent": 3, "windowDurationMins": 300, "resetsAt": 2000010000}
            }
        }
        selected = select_five_hour(normalize_rate_limits(payload, 2000000000))
        self.assertEqual("selected", selected.status)
        self.assertEqual("secondary", selected.window.slot)

    def test_multiple_five_hour_buckets_prefer_the_codex_bucket(self):
        payload = {
            "rateLimitsByLimitId": {
                "other": {"primary": {"usedPercent": 5, "windowDurationMins": 300, "resetsAt": 2000018000}},
                "codex": {"primary": {"usedPercent": 2, "windowDurationMins": 300, "resetsAt": 2000010000}}
            },
            "rateLimits": {}
        }
        selected = select_five_hour(normalize_rate_limits(payload, 2000000000))
        self.assertEqual("codex", selected.window.limit_id)

    def test_ambiguous_same_duration_windows_are_not_guessed(self):
        payload = {
            "rateLimitsByLimitId": {
                "first": {"primary": {"usedPercent": 5, "windowDurationMins": 300, "resetsAt": 2000018000}},
                "second": {"primary": {"usedPercent": 2, "windowDurationMins": 300, "resetsAt": 2000010000}}
            },
            "rateLimits": {}
        }
        self.assertEqual("ambiguous", select_five_hour(normalize_rate_limits(payload, 2000000000)).status)

    def test_weekly_account_cannot_borrow_a_model_window(self):
        from sentinel.classifier import classify
        def bucket(name, minutes):
            return {"limitId": name, "primary": {"usedPercent": 0,
                    "windowDurationMins": minutes, "resetsAt": 2000018000}}
        limits = {"codex": bucket("codex", 10080), "other": bucket("other", 300)}
        observations = [normalize_rate_limits({"rateLimitsByLimitId": limits}, t)
                        for t in range(2000000000, 2000000040, 10)]
        self.assertEqual("ABSENT", classify(observations).state)
        self.assertTrue(all(s.valid_weekly_only for s in observations))
        self.assertIsNone(select_five_hour(observations[-1]).window)

    def test_unknown_restriction_is_a_block_without_retaining_free_text(self):
        snapshot = normalize_rate_limits({"rateLimits": {
            "limitId": "codex", "rateLimitReachedType": "new_private_failure",
            "primary": {"usedPercent": 0, "windowDurationMins": 300, "resetsAt": 2000018000}
        }}, 2000000000)
        self.assertEqual("usage_restricted", select_five_hour(snapshot).window.blocked_reason)
        self.assertNotIn("new_private_failure", repr(snapshot))

    def test_malformed_window_is_ignored_without_raising(self):
        payload = {"rateLimits": {"primary": {"usedPercent": "many", "windowDurationMins": 300}}}
        snapshot = normalize_rate_limits(payload, 2000000000)
        self.assertEqual((), snapshot.windows)


class UsagePolicyNormalizationTests(unittest.TestCase):
    def test_explicit_policy_flags_are_normalized_without_account_data(self):
        for allowed in (True, False, None):
            with self.subTest(allowed=allowed):
                snapshot = normalize_rate_limits({
                    "ordinaryUsageAllowed": allowed,
                    "accountId": "private-account",
                    "rateLimits": {"limitId": "codex", "spendControlReached": True},
                    "rateLimitsByLimitId": {"codex": {"spendControlReached": False}},
                }, 20)
                self.assertIs(allowed, snapshot.ordinary_usage_allowed)
                self.assertIs(snapshot.spend_control_reached, True)
                self.assertNotIn("private-account", repr(snapshot))

    def test_unrelated_bucket_and_non_boolean_fields_do_not_authorize_or_clear(self):
        snapshot = normalize_rate_limits({
            "ordinaryUsageAllowed": 1,
            "rateLimitsByLimitId": {"codex_other": {"spendControlReached": True},
                                    "codex": {"spendControlReached": None}},
        }, 20)
        self.assertIsNone(snapshot.ordinary_usage_allowed)
        self.assertIsNone(snapshot.spend_control_reached)


if __name__ == "__main__":
    unittest.main()

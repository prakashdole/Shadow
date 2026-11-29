"""Scripted held-out accounting. These numbers are not a live model score."""

import json
from unittest import TestCase

from shadow.pair_cases import DEV, HELDOUT, threads_of
from shadow.pair_eval import assert_split, blind_sample, evaluate, score_recorded, summarize


def _expected_calls(case):
    if case["gemini_reply"] == case["sonnet_reply"]:
        return 2
    if case["review"] == "revision":
        return 4
    return 3


class PairEvalTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = evaluate(HELDOUT, sleep=lambda _s: None)
        cls.summary = summarize(cls.rows)

    def test_split_and_categories(self):
        assert_split()
        self.assertEqual(len(HELDOUT), 60)
        self.assertEqual(len(threads_of(HELDOUT)), 60)
        self.assertFalse(threads_of(HELDOUT) & threads_of(DEV))
        self.assertGreaterEqual(len(DEV), 10)

    def test_scripted_exchange_accounting(self):
        summary = self.summary
        self.assertEqual(summary["evidence"], "scripted_protocol")
        self.assertEqual(summary["owner_preference"], "unverified")
        self.assertTrue(summary["both_models_required"])
        self.assertEqual(summary["rubric"], "pair-rubric-1")
        self.assertEqual(summary["cases"], 60)
        self.assertEqual(summary["calls"], sum(_expected_calls(case) for case in HELDOUT))
        self.assertEqual(summary["discarded_better"], 5)
        self.assertGreater(summary["rescued_off_topic"], 0)
        self.assertGreater(summary["sonnet_acceptable"], summary["gemini_acceptable"])
        ids = {row["id"] for row in self.rows if row["sent_worse"]}
        self.assertEqual(ids, {"h-roast-8", "h-q-8", "h-shift-8", "h-hing-8", "h-media-6"})

    def test_blind_sample_hides_model_names(self):
        sample = blind_sample(self.rows, limit=6, seed=1)
        self.assertGreaterEqual(len(sample), 1)
        blob = json.dumps(sample).casefold()
        for banned in ("gemini", "sonnet", "claude", "kiro"):
            self.assertNotIn(banned, blob)
        self.assertTrue(all(item["owner_preference"] == "unverified" for item in sample))

    def test_recorded_score_uses_the_saved_proposals(self):
        case = {
            "id": "x", "category": "roast", "thread": "x", "sample": False,
            "forbid": ["dinner"], "expect": "reply", "address": ["lame"],
        }
        rescued = score_recorded([case], [{
            "id": "x", "gemini": "dinner later", "sonnet": "that was lame",
            "joint": "that was lame", "action": "reply", "calls": 3,
            "provider_ms": 10, "tokens": 4,
        }])
        worse = score_recorded([case], [{
            "id": "x", "gemini": "dinner later", "sonnet": "that was lame",
            "joint": "dinner later", "action": "reply", "calls": 3,
            "provider_ms": 10, "tokens": 4,
        }])
        self.assertTrue(rescued[0]["rescued"])
        self.assertFalse(rescued[0]["sent_worse"])
        self.assertTrue(worse[0]["sent_worse"])
        self.assertFalse(worse[0]["rescued"])

    def test_historical_reply_is_not_model_input(self):
        roast = next(case for case in HELDOUT if case["id"] == "h-roast-1")
        self.assertEqual(roast["reference"], "the lighthouse is blue")
        self.assertNotIn("the lighthouse is blue", json.dumps(roast["bubbles"]))

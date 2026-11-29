"""Both models propose. A failed model queues the turn instead of sending the other draft."""

import json
from unittest import TestCase

from shadow.gemini_client import ProviderFailure
from shadow.pair_reply import VOICE, exchange, parse_proposal, parse_review


def _pack(reply, why="the latest line asks for this", *, model="gemini-3.5-flash-lite", provider="gemini"):
    return {
        "text": json.dumps({"reply": reply, "why": why}),
        "model": model, "requested": model, "provider": provider,
        "usage": {"prompt_tokens": 3, "output_tokens": 2},
    }


class PairReplyTests(TestCase):
    def test_voice_is_the_owner_instruction(self):
        self.assertIn("MCBC", VOICE)
        self.assertIn("Answer what the person just said.", VOICE)
        self.assertNotIn("profanity quota", VOICE.casefold())

    def test_identical_proposals_skip_review(self):
        calls = {"n": 0}

        def gemini(system, user):
            calls["n"] += 1
            self.assertIn(VOICE, system)
            self.assertNotIn("the lighthouse is blue", user)
            return _pack("8")

        def sonnet(system, user):
            calls["n"] += 1
            return _pack("8", model="claude-sonnet-5.5", provider="kiro")

        result = exchange(
            [{"side": "in", "text": "what time"}], gemini, sonnet, latest=["what time"], sleep=lambda _s: None)
        self.assertEqual(result["action"], "reply")
        self.assertEqual(result["reply"], "8")
        self.assertEqual(result["calls"], 2)
        self.assertEqual(calls["n"], 2)
        self.assertTrue(result["routes"][0]["confirmed"])
        self.assertTrue(result["routes"][1]["confirmed"])

    def test_disagreement_reviews_once(self):
        def gemini(system, user):
            return _pack("later")

        def sonnet(system, user):
            if "proposal_a" in user:
                return {
                    "text": json.dumps({
                        "reply": "8", "why": "they asked what time",
                        "picked": "b", "changed_meaning": False, "new_fact": False,
                    }),
                    "model": "claude-sonnet-5.5", "requested": "claude-sonnet-5.5", "provider": "kiro",
                    "usage": {"input_tokens": 4, "output_tokens": 2},
                }
            return _pack("8", model="claude-sonnet-5.5", provider="kiro")

        result = exchange(
            [{"side": "out", "text": "i'll be there at 8"}, {"side": "in", "text": "what time"}],
            gemini, sonnet, latest=["what time"], sleep=lambda _s: None)
        self.assertEqual(result["reply"], "8")
        self.assertEqual(result["calls"], 3)
        self.assertEqual(result["tokens"], 3 + 2 + 4 + 2 + 3 + 2)

    def test_new_fact_gets_one_final_check_and_can_hold(self):
        def gemini(system, user):
            if "Another pass changed the reply" in system:
                return {
                    "text": json.dumps({
                        "reply": "", "why": "the candidate adds a time that is not in this conversation",
                        "accept": False, "unclear": False,
                    }),
                    "model": "gemini-3.5-flash-lite", "requested": "gemini-3.5-flash-lite",
                    "provider": "gemini", "usage": {"prompt_tokens": 1, "output_tokens": 1},
                }
            return _pack("soon")

        def sonnet(system, user):
            if "proposal_a" in user:
                return {
                    "text": json.dumps({
                        "reply": "i'll be there at 9", "why": "a revised arrival",
                        "picked": "revision", "changed_meaning": True, "new_fact": True,
                    }),
                    "model": "claude-sonnet-5.5", "requested": "claude-sonnet-5.5", "provider": "kiro",
                    "usage": {"prompt_tokens": 1, "output_tokens": 1},
                }
            return _pack("on my way", model="claude-sonnet-5.5", provider="kiro")

        result = exchange(
            [{"side": "in", "text": "when"}], gemini, sonnet, latest=["when"], sleep=lambda _s: None)
        self.assertEqual(result["action"], "hold")
        self.assertEqual(result["reply"], "")
        self.assertEqual(result["calls"], 4)

    def test_one_provider_failure_does_not_send_the_other_draft(self):
        def gemini(system, user):
            raise ProviderFailure("timeout")

        def sonnet(system, user):
            return _pack("8", model="claude-sonnet-5.5", provider="kiro")

        result = exchange(
            [{"side": "in", "text": "what time"}], gemini, sonnet, latest=["what time"],
            sleep=lambda _s: None, attempts=1)
        self.assertEqual(result["action"], "queued")
        self.assertEqual(result["reply"], "")
        self.assertEqual(result["error"], "timeout")

    def test_timeout_retries_then_uses_the_later_answer(self):
        state = {"n": 0}

        def gemini(system, user):
            state["n"] += 1
            if state["n"] < 3:
                raise ProviderFailure("rate_limited")
            return _pack("8")

        def sonnet(system, user):
            return _pack("8", model="claude-sonnet-5.5", provider="kiro")

        result = exchange(
            [{"side": "in", "text": "what time"}], gemini, sonnet, latest=["what time"], sleep=lambda _s: None)
        self.assertEqual(result["reply"], "8")
        self.assertEqual(state["n"], 3)

    def test_a_leak_is_not_a_sendable_reply(self):
        with self.assertRaises(ValueError):
            parse_proposal(json.dumps({"reply": "as an ai I would say 8", "why": "the question"}))
        with self.assertRaises(ValueError):
            parse_review(json.dumps({
                "reply": "proposal_a is better", "why": "comparison",
                "picked": "revision", "changed_meaning": True, "new_fact": False,
            }))

    def test_omitted_model_id_is_not_confirmed(self):
        def gemini(system, user):
            packed = _pack("8")
            packed["model"] = None
            return packed

        def sonnet(system, user):
            packed = _pack("8", model="claude-sonnet-5.5", provider="kiro")
            packed["model"] = None
            return packed

        result = exchange(
            [{"side": "in", "text": "what time"}], gemini, sonnet, latest=["what time"], sleep=lambda _s: None)
        self.assertEqual(result["reply"], "8")
        self.assertFalse(result["routes"][0]["confirmed"])
        self.assertFalse(result["routes"][1]["confirmed"])

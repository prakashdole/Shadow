"""Cursor identity: keys when the page has them, side and text when it does not."""

from unittest import TestCase

from shadow.dm_cursor import align, open_turn, project, turn_key


class CursorTests(TestCase):
    def test_two_identical_texts_with_different_keys_are_two_messages(self):
        visible = [
            {"key": "a", "side": "in", "text": "ok", "arrived": 1},
            {"key": "b", "side": "in", "text": "ok", "arrived": 2},
        ]
        fresh = align([], visible)
        turn, problem = open_turn(fresh)
        self.assertIsNone(problem)
        self.assertEqual([message["key"] for message in turn], ["a", "b"])
        self.assertEqual(len({turn_key([message]) for message in turn}), 2)

    def test_reloaded_keys_fall_back_to_side_and_text(self):
        stored = project([{"key": "old", "side": "out", "text": "hey"}])
        visible = [
            {"key": "new", "side": "out", "text": "hey"},
            {"key": "new-2", "side": "in", "text": "yo"},
        ]
        fresh = align(stored, visible)
        self.assertEqual([message["text"] for message in fresh], ["yo"])

    def test_outbound_closes_the_turn_before_it(self):
        fresh = [
            {"key": "1", "side": "in", "text": "a"},
            {"key": "2", "side": "out", "text": "b"},
            {"key": "3", "side": "in", "text": "c"},
        ]
        turn, problem = open_turn(fresh)
        self.assertIsNone(problem)
        self.assertEqual([message["text"] for message in turn], ["c"])

    def test_unknown_sender_is_not_a_turn(self):
        turn, problem = open_turn([{"key": "", "side": "unknown", "text": "x"}])
        self.assertEqual(turn, [])
        self.assertEqual(problem, "unknown_sender")

    def test_project_drops_message_text_fields_the_cursor_does_not_store(self):
        stored = project([{"key": "a", "side": "in", "text": "hi", "arrived": 9, "media": "reel"}])
        self.assertEqual(stored, [{"key": "a", "side": "in", "text": "hi"}])

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from moderator import ROOT, compile_rules, correction, poll, reply


class ModeratorTests(unittest.TestCase):
    def setUp(self):
        self.rules = compile_rules(json.loads((ROOT / "rules.json").read_text()))
        self.message = dict(chat=dict(type="group", id=-42), message_id=9,
                            date=101, text="خداوند، خداوند!")
        self.update = dict(update_id=7, message=self.message)

    def test_suggestion(self):
        payload = reply(self.update, "-42", self.rules)
        self.assertEqual(payload["reply_to_message_id"], 9)
        self.assertEqual(payload["chat_id"], -42)
        self.assertEqual(payload["text"].count("به‌جای «خداوند» بنویسید «خدا»."), 1)
        self.assertIsNone(correction("خدا خداوندگار", self.rules))

    def test_filters(self):
        self.assertIsNone(reply(self.update, "-1", self.rules))
        for change in [{"from": {"is_bot": True}}, {"chat": dict(type="private", id=-42)}]:
            self.assertIsNone(reply({"message": self.message | change}, "-42", self.rules))
        self.assertIsNone(reply({"edited_message": self.message}, "-42", self.rules))

    def test_caption_and_pattern(self):
        self.message.pop("text")
        self.message["caption"] = "خداوند foo   bar"
        rules = self.rules + compile_rules([dict(pattern=r"foo\s+bar", replacement="baz")])
        self.assertEqual(reply(self.update, "-42", rules)["text"].count("بنویسید"), 2)

    def test_poll(self):
        old = dict(update_id=6, message=self.message | {"date": 99})
        call = Mock(side_effect=[[old, self.update], {}, [self.update]])
        with TemporaryDirectory() as directory:
            checkpoint = Path(directory) / "offset"
            for _ in range(2):
                poll(call, "-42", self.rules, checkpoint, 100)
            self.assertEqual(checkpoint.read_text(), "8")
        self.assertEqual(call.call_count, 3)
        self.assertEqual(call.call_args_list[1].args, ("sendMessage",))
        call.assert_called_with("getUpdates", timeout=20, offset=8)

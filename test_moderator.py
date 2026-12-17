from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import json
from unittest.mock import Mock, patch

from moderator import load_template, compile_rules, correction, poll, reply


class ModeratorTests(unittest.TestCase):
    def setUp(self):
        self.rules = compile_rules([
            dict(word="درود", replacement="سلام"),
            dict(abbreviation="نم", replacement="نمونه"),
        ])
        self.message = dict(chat=dict(type="group", id=-42), message_id=9,
                            date=101, text="درود، درود!")
        self.update = dict(update_id=7, message=self.message)

    def test_suggestion(self):
        payload = reply(self.update, "-42", self.rules)
        self.assertEqual(payload["reply_to_message_id"], 9)
        self.assertEqual(payload["chat_id"], -42)
        self.assertEqual(payload["text"].count("به‌جای «درود» بنویسید «سلام»."), 1)
        self.assertIsNone(correction("سلام درودگار", self.rules))

    def test_abbreviations(self):
        for form in ["(نم)", ")نم(", "( ن. م. )", "(ن‌م)"]:
            self.assertIn("«نمونه»", correction("نام" + form, self.rules))
        self.assertIsNone(correction("نم (نمونه) (نم(", self.rules))

    def test_languages(self):
        entries = {"fa": [], "en": [{"word": "teh", "replacement": "the"}]}
        self.assertEqual(compile_rules(entries), [])
        self.message["text"] = "teh"
        payload = reply(self.update, "-42", compile_rules(entries, "en"), "en")
        self.assertEqual(payload["text"], "Please edit your message.\nReplace “teh” with “the”.")
        with self.assertRaises(ValueError):
            compile_rules({"en": []}, "fa")

    def test_template(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "custom.json"
            data = dict(reply="[{suggestions}]!", suggestion="{new} replaces {old}")
            path.write_text(json.dumps(data))
            with patch("moderator.translations", return_value=load_template(path)):
                self.assertEqual(correction("درود", self.rules), "[سلام replaces درود]!")
            data["reply"] = "{unknown}"
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                load_template(path)

    def test_separators(self):
        for gap in [" ", "   ", "-", "--", " ‐ ", "–", "‌", "‍", "\u200b", "\u00a0"]:
            for form in ["در" + gap + "ود", gap.join("درود"), "(ن" + gap + "م)"]:
                self.assertIn(f"«{form}»", correction(form, self.rules))
        for text in ["بدر ود", "در-ودگار", "در\nود", "در.ود"]:
            self.assertIsNone(correction(text, self.rules))

    def test_filters(self):
        self.assertIsNone(reply(self.update, "-1", self.rules))
        for change in [{"from": {"is_bot": True}}, {"chat": dict(type="private", id=-42)}]:
            self.assertIsNone(reply({"message": self.message | change}, "-42", self.rules))
        self.assertIsNone(reply({"edited_message": self.message}, "-42", self.rules))

    def test_caption_and_pattern(self):
        self.message.pop("text")
        self.message["caption"] = "درود foo   bar"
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

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import json
from unittest.mock import Mock, patch

from moderator import BaleError, bale, load_template, compile_rules, correction, poll, reply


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

    def test_permanent_rejection_does_not_block_next_message(self):
        later = dict(update_id=8, message=self.message | {"message_id": 12, "from": {"id": 2}})
        for code in (400, 403, 413):
            call = Mock(side_effect=[[later, self.update], BaleError(code), {}])
            with TemporaryDirectory() as directory, patch("builtins.print"):
                checkpoint = Path(directory) / "offset"
                poll(call, "-42", self.rules, checkpoint, 100)
                self.assertEqual(checkpoint.read_text(), "9")
                self.assertEqual(call.call_args.kwargs["reply_to_message_id"], 12)

    def test_retry_after_explicit_rejection(self):
        call = Mock(side_effect=[[self.update], BaleError(429), [self.update], {}])
        with TemporaryDirectory() as directory:
            checkpoint = Path(directory) / "offset"
            with self.assertRaises(BaleError):
                poll(call, "-42", self.rules, checkpoint, 100)
            poll(call, "-42", self.rules, checkpoint, 100)
            self.assertEqual(call.call_count, 4)
            self.assertEqual(checkpoint.read_text(), "8")

    def test_uncertain_delivery_and_duplicate_update(self):
        for result in (TimeoutError(), BaleError(503), {}, ValueError()):
            duplicate = dict(self.update, update_id=8)
            call = Mock(side_effect=[[self.update], result, [duplicate]])
            with TemporaryDirectory() as directory, patch("builtins.print"):
                checkpoint = Path(directory) / "offset"
                poll(call, "-42", self.rules, checkpoint, 100)
                poll(call, "-42", self.rules, checkpoint, 100)
                self.assertEqual(call.call_count, 3)
                self.assertEqual(checkpoint.read_text(), "9")

    def test_crash_before_offset_write(self):
        call = Mock(side_effect=[[self.update], SystemExit(), [self.update]])
        with TemporaryDirectory() as directory:
            checkpoint = Path(directory) / "offset"
            with self.assertRaises(SystemExit):
                poll(call, "-42", self.rules, checkpoint, 100)
            poll(call, "-42", self.rules, checkpoint, 100)
            self.assertEqual(call.call_count, 3)

    def test_poll_timeout_is_retryable(self):
        call = Mock(side_effect=[TimeoutError(), [self.update], {}])
        with TemporaryDirectory() as directory:
            checkpoint = Path(directory) / "offset"
            with self.assertRaises(TimeoutError):
                poll(call, "-42", self.rules, checkpoint, 100)
            poll(call, "-42", self.rules, checkpoint, 100)
            self.assertEqual(call.call_count, 3)

    def test_rate_limit(self):
        from io import BytesIO
        from urllib.error import HTTPError
        error = HTTPError("https://example.invalid", 429, "", {},
                          BytesIO(b'{"parameters":{"retry_after":90}}'))
        with patch("moderator.urlopen", side_effect=error):
            with self.assertRaises(BaleError) as caught:
                bale("dummy", "getUpdates")
        self.assertEqual(caught.exception.retry_after, 90)

    def test_api_error_in_successful_http_response(self):
        from io import BytesIO
        with patch("moderator.urlopen", return_value=BytesIO(b'{"ok":false,"error_code":400}')):
            with self.assertRaises(BaleError) as caught:
                bale("dummy", "sendMessage")
        self.assertEqual(caught.exception.code, 400)

    def simulate_burst(self, events):
        sent = []
        with TemporaryDirectory() as directory:
            checkpoint = Path(directory) / "offset"
            for index, (timestamp, sender) in enumerate(events, 1):
                message = self.message | {"message_id": index}
                if sender is not None:
                    message["from"] = {"id": sender}
                call = Mock(side_effect=[[dict(update_id=index, message=message)], {}])
                with patch("moderator.time.time", return_value=timestamp):
                    poll(call, "-42", self.rules, checkpoint, 100)
                if call.call_count == 2:
                    sent.append(call.call_args.kwargs["reply_to_message_id"])
                self.assertEqual(int(checkpoint.read_text()), index + 1)
        return sent

    def test_user_cooldown(self):
        self.assertEqual(self.simulate_burst([(0, 1), (1, 2), (29, 1), (30, 1)]), [1, 2, 4])

    def test_group_window(self):
        events = [(i, i) for i in range(6)] + [(59, 7), (60, 8), (60, 9)]
        self.assertEqual(self.simulate_burst(events), [1, 2, 3, 4, 5, 8])

    def test_anonymous_sender(self):
        self.assertEqual(self.simulate_burst([(0, None), (1, None), (1, 1)]), [1, 3])

    @patch.dict("os.environ", USER_COOLDOWN_SECONDS="90", GROUP_REPLIES_PER_MINUTE="1")
    def test_custom_limits(self):
        self.assertEqual(self.simulate_burst([(0, 1), (10, 2), (61, 1), (90, 1)]), [1, 4])
